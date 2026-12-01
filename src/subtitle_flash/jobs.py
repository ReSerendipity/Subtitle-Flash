"""Job orchestration: long-audio chunking, progress, cancel, segment building."""
from __future__ import annotations

import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Dict, List, Optional


from .audio import AudioError, chunk_audio, decode_to_mono_16k, probe
from .engine import CANCELLATION_MESSAGE, EngineCancelled, Transcriber
from .formats import Segment, Word, group_words_into_segments

STATUS_PENDING = "PENDING"
STATUS_RUNNING = "RUNNING"
STATUS_DONE = "DONE"
STATUS_CANCELLED = "CANCELLED"
STATUS_ERROR = "ERROR"


class JobCancelled(Exception):
    pass


@dataclass
class Job:
    id: str
    source: str
    language: str  # "auto" | "zh" | "en"
    timestamps: bool
    status: str = STATUS_PENDING
    stage: str = ""
    progress: float = 0.0
    error: str = ""
    segments: List[Segment] = field(default_factory=list)
    words: List[Word] = field(default_factory=list)
    duration: float = 0.0
    detected_language: str = ""
    engine_name: str = ""
    vram_gb: float = 0.0
    #: 有界重试计数：分块/对齐的瞬时失败自动重试，但绝不超过 max_retries。
    retries: int = 0
    retry_log: List[str] = field(default_factory=list)
    cancel_event: threading.Event = field(default_factory=threading.Event)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "source": os.path.basename(self.source),
            "language": self.language,
            "timestamps": self.timestamps,
            "status": self.status,
            "stage": self.stage,
            "progress": round(self.progress, 4),
            "error": self.error,
            "segments": [s.to_dict(include_words=True) for s in self.segments],
            "word_count": len(self.words),
            "duration": round(self.duration, 3),
            "detected_language": self.detected_language,
            "engine": self.engine_name,
            "vram_gb": self.vram_gb,
            "retries": self.retries,
            "retry_log": list(self.retry_log),
        }


class JobRunner:
    def __init__(self, engine: Transcriber, max_workers: int = 1, max_retries: int = 2):
        self.engine = engine
        self.jobs: Dict[str, Job] = {}
        self.max_retries = max(0, max_retries)
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="subtitle")
        self._lock = threading.Lock()
        self._state_lock = threading.RLock()

    @staticmethod
    def _chunk_variant(samples, attempt: int) -> tuple:
        """返回 (重试样本, 相对原分块的时间偏移)。

        0 原样；1 去掉首尾各 0.5 s（偏移 +0.5 s）；2 取前半段（偏移 0）。
        极短样本不足 1 s 时无法裁切，回退原样且偏移 0，避免制造空输入。
        """
        if attempt == 1:
            trim = min(int(0.5 * 16000), len(samples) // 2)
            if trim > 0:
                return samples[trim : len(samples) - trim], trim / 16000.0
        return (samples[: len(samples) // 2] if attempt == 2 else samples), 0.0

    def _bind_engine_cancel(self, job: Job) -> None:
        if hasattr(self.engine, "cancel_event"):
            self.engine.cancel_event = job.cancel_event

    def _run_chunk(self, job: Job, chunk, lang_arg: str | None):
        """转写 + 对齐整体有界重试；AudioError/取消不重试（根因明确）。"""
        last_exc: Exception | None = None
        best: tuple[str, str, list, float] | None = None
        for attempt in range(self.max_retries + 1):
            self._check_cancel(job)
            self._bind_engine_cancel(job)
            samples, retry_offset = self._chunk_variant(chunk.samples, attempt)
            if attempt:
                job.stage = f"重试分块 {chunk.index + 1}/{attempt}"
            try:
                text, lang = self.engine.transcribe_chunk(samples, lang_arg)
                self._check_cancel(job)
                words = []
                if job.timestamps and text.strip():
                    words = self.engine.align(samples, text, lang or "Chinese")
                    self._check_cancel(job)
                result = (text, lang, words, retry_offset)
                if best is None or len(text) > len(best[0]):
                    best = result
                if text.strip():
                    return result
            except (AudioError, JobCancelled, EngineCancelled):
                raise
            except Exception as exc:  # noqa: BLE001 - 瞬时失败才重试，最终仍显式报错
                last_exc = exc
                job.retries += 1
                job.retry_log.append(
                    f"分块 {chunk.index + 1} 第 {attempt + 1} 次失败：{type(exc).__name__}: {exc}"
                )
            if attempt < self.max_retries:
                job.stage = f"重试分块 {chunk.index + 1}（{attempt + 1}/{self.max_retries}）"
        if best is not None:
            return best
        raise last_exc or RuntimeError(f"分块 {chunk.index + 1} 失败且无可用结果")

    def create(self, source: str, language: str, timestamps: bool) -> Job:
        job = Job(
            id=uuid.uuid4().hex[:12],
            source=os.path.abspath(source),
            language=language,
            timestamps=timestamps,
        )
        with self._lock:
            self.jobs[job.id] = job
        self._pool.submit(self._run, job)
        return job

    def get(self, job_id: str) -> Optional[Job]:
        return self.jobs.get(job_id)

    def cancel(self, job_id: str) -> bool:
        with self._state_lock:
            job = self.jobs.get(job_id)
            if job is None or job.status not in (STATUS_PENDING, STATUS_RUNNING):
                return False
            job.cancel_event.set()
            job.stage = CANCELLATION_MESSAGE
            job.error = CANCELLATION_MESSAGE
            return True

    def _finish(self, job: Job, status: str, error: str, stage: str) -> None:
        """在取消与终态提交的共享锁内做最终状态裁决。"""
        with self._state_lock:
            if job.cancel_event.is_set():
                status = STATUS_CANCELLED
                stage = CANCELLATION_MESSAGE
                if not error:
                    error = f"已取消：{CANCELLATION_MESSAGE}"
                job.words = []
                job.segments = []
                job.progress = min(job.progress, 0.9)
            job.stage = stage
            job.error = error
            job.status = status

    def _check_cancel(self, job: Job) -> None:
        if job.cancel_event.is_set():
            raise JobCancelled(CANCELLATION_MESSAGE)

    def _run(self, job: Job) -> None:
        self._finish(job, STATUS_RUNNING, "", "")
        job.engine_name = getattr(self.engine, "name", "unknown")
        try:
            self._check_cancel(job)
            info = probe(job.source)
            job.duration = info.duration
            samples, sr = decode_to_mono_16k(job.source)
            chunks = chunk_audio(samples, sr, chunk_seconds=30.0)
            if not chunks:
                self._finish(job, STATUS_ERROR, "音频为空或长度不足", job.stage)
                return

            lang_arg = None if job.language == "auto" else {"zh": "Chinese", "en": "English"}[
                job.language
            ]
            all_words: List[Word] = []
            texts: List[str] = []
            detected = ""
            total = len(chunks) * (2 if job.timestamps else 1)
            done = 0

            for chunk in chunks:
                self._check_cancel(job)
                self._bind_engine_cancel(job)
                job.stage = f"转写 {chunk.index + 1}/{len(chunks)}"
                text, lang, words, retry_offset = self._run_chunk(job, chunk, lang_arg)
                if lang:
                    detected = lang
                texts.append(text)
                done += 1
                job.progress = 0.9 * (done / total)

                if job.timestamps:
                    self._check_cancel(job)
                    for w in words:
                        all_words.append(
                            Word(
                                text=w.text,
                                start=round(w.start + chunk.offset + retry_offset, 3),
                                end=round(w.end + chunk.offset + retry_offset, 3),
                            )
                        )
                    done += 1
                    job.progress = 0.9 * (done / total)

            self._check_cancel(job)
            job.detected_language = detected
            job.words = all_words
            if job.timestamps and all_words:
                job.segments = group_words_into_segments(all_words, detected or job.language)
            else:
                full_text = "".join(texts) if (detected or "").lower().startswith("chinese") else " ".join(
                    t for t in texts if t
                )
                segs = [
                    Segment(id=1, start=0.0, end=job.duration, text=full_text.strip(), words=[])
                ] if full_text.strip() else []
                job.segments = segs
            job.progress = 1.0
            vram = getattr(self.engine, "peak_vram_gb", None)
            if callable(vram):
                job.vram_gb = vram()
            self._finish(job, STATUS_DONE, "", "done")
        except (JobCancelled, EngineCancelled):
            job.words = []
            job.segments = []
            self._finish(
                job,
                STATUS_CANCELLED,
                f"已取消：{CANCELLATION_MESSAGE}",
                CANCELLATION_MESSAGE,
            )
        except AudioError as exc:
            self._finish(job, STATUS_ERROR, f"{type(exc).__name__}: {exc}", job.stage)
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._finish(job, STATUS_ERROR, f"{type(exc).__name__}: {exc}", job.stage)

    def edit_segments(self, job_id: str, edits: List[dict]) -> List[Segment]:
        job = self.jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        by_id = {seg.id: seg for seg in job.segments}
        for item in edits:
            seg = by_id.get(int(item["id"]))
            if seg is None:
                continue
            text = str(item.get("text", "")).strip()
            if text:
                seg.text = text
        return job.segments

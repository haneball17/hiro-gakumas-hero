"""Host bridge layer translating Hiro runtime objects to hiro_local_core."""

from .exam_r2 import HostFrameAdapter, R2ExamBridge

__all__ = ["HostFrameAdapter", "R2ExamBridge"]

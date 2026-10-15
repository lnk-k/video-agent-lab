import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    max_upload_bytes: int = 512 * 1024 * 1024
    media_timeout: int = 300
    asr_model: str = "small"
    asr_timeout: int = 900
    asr_revision: str = "536b0662742c02347bc0e980a01041f333bce120"

    @classmethod
    def from_env(cls):
        return cls(
            Path(os.getenv("VIDEO_AGENT_DATA_DIR", "data")).resolve(),
            int(os.getenv("VIDEO_AGENT_MAX_UPLOAD_MB", "512")) * 1024 * 1024,
            int(os.getenv("VIDEO_AGENT_MEDIA_TIMEOUT", "300")),
            os.getenv("VIDEO_AGENT_ASR_MODEL", "small"),
            int(os.getenv("VIDEO_AGENT_ASR_TIMEOUT", "900")),
            os.getenv("VIDEO_AGENT_ASR_REVISION", "536b0662742c02347bc0e980a01041f333bce120"),
        )

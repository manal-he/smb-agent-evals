from __future__ import annotations

from pathlib import Path

import pytest

from smb_agent.agent.llm.mock import MockLLM
from smb_agent.agent.service import AgentService
from smb_agent.config import Settings


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path, env="test", _env_file=None)  # type: ignore[call-arg]


@pytest.fixture
def service(settings: Settings) -> AgentService:
    return AgentService(settings, llm=MockLLM())

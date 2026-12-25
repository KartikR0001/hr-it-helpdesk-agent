from pathlib import Path

from pydantic_settings import BaseSettings

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    ollama_base_url: str = "http://localhost:11434"
    llm_model: str = "qwen3:8b"
    llm_thinking: bool = False
    mcp_url: str = "http://localhost:8001/mcp"
    whisper_model: str = "small.en"
    policies_dir: Path = ROOT / "policies"
    chroma_dir: Path = ROOT / ".data" / "chroma"


settings = Settings()

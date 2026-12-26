from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    ollama_base_url: str = "http://localhost:11434"
    llm_model: str = "qwen3:8b"
    llm_thinking: bool = False
    token_secret: SecretStr = SecretStr("")  # signs sessions and MCP calls; checked at startup
    demo_login: bool = False  # lets anyone log in as any employee, for demos only
    allowed_hosts: list[str] = ["localhost", "127.0.0.1"]  # names under which browsers may open the app
    mcp_url: str = "http://localhost:8001/mcp"
    whisper_model: str = "small.en"
    # The only addresses an answer may contain. Kept here and not read from the policy files, so that
    # whoever can edit a policy cannot add one.
    allowed_link_hosts: set[str] = {"password.acme.example"}
    allowed_emails: set[str] = {"it-helpdesk@acme.example", "security@acme.example"}
    policies_dir: Path = ROOT / "policies"
    chroma_dir: Path = ROOT / ".data" / "chroma"


settings = Settings()

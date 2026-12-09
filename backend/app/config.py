"""Settings, read from the .env file at the project root (D:\\Thesis\\.env)."""
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "")
GLM_MODEL = os.environ.get("GLM_MODEL", "glm-5.3")
OPENROUTER_MODEL = os.environ.get("OPENROUTER_MODEL", "nvidia/nemotron-3-ultra-550b-a55b:free")

# Model providers with an OpenAI-compatible chat API. The app uses OpenRouter; the others are for
# experiments/debate_trial.py. A key or address from a provider's China site needs that site's
# base URL (api.moonshot.cn, dashscope.aliyuncs.com): set it in .env.
PROVIDERS = {
    "glm": {"base_url": os.environ.get("GLM_BASE_URL", "https://api.z.ai/api/paas/v4"),
            "key": os.environ.get("GLM_API_KEY", ""), "model": GLM_MODEL,
            "extra": {"thinking": {"type": "disabled"}} if GLM_MODEL in ("glm-4.5-flash", "glm-4.7-flash")
                     else {"reasoning_effort": "low"}},
    "openrouter": {"base_url": "https://openrouter.ai/api/v1", "key": OPENROUTER_API_KEY,
                   "model": OPENROUTER_MODEL, "extra": {"reasoning": {"enabled": True}}},
    "deepseek": {"base_url": os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
                 "key": os.environ.get("DEEPSEEK_API_KEY", ""),
                 "model": os.environ.get("DEEPSEEK_MODEL", "deepseek-chat"), "extra": {}},
    "qwen": {"base_url": os.environ.get("QWEN_BASE_URL", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"),
             "key": os.environ.get("DASHSCOPE_API_KEY", ""),
             "model": os.environ.get("QWEN_MODEL", "qwen-plus"), "extra": {}},
    "kimi": {"base_url": os.environ.get("KIMI_BASE_URL", "https://api.moonshot.ai/v1"),
             "key": os.environ.get("MOONSHOT_API_KEY", ""),
             "model": os.environ.get("KIMI_MODEL", "kimi-latest"), "extra": {}},
    # GroqCloud free tier (2026-11): 30 requests/min, 1K/day, 8K tokens/min, 200K tokens/day for gpt-oss-120b.
    # Low reasoning effort keeps a query near 25K tokens, so about 7 queries a day.
    "groq": {"base_url": "https://api.groq.com/openai/v1", "key": os.environ.get("GROQ_API_KEY", ""),
             "model": os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b"),
             "extra": {"reasoning_effort": os.environ.get("GROQ_REASONING_EFFORT", "low")}},
}
KEY_NAMES = {"openrouter": "OPENROUTER_API_KEY", "deepseek": "DEEPSEEK_API_KEY",
             "glm": "GLM_API_KEY",
             "qwen": "DASHSCOPE_API_KEY", "kimi": "MOONSHOT_API_KEY", "groq": "GROQ_API_KEY"}
# The provider the app and Experiment 1 use. Every stored note records its model, so runs never mix.
LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "openrouter")
if LLM_PROVIDER not in PROVIDERS:
    raise ValueError(f"LLM_PROVIDER must be one of {', '.join(PROVIDERS)}, not {LLM_PROVIDER!r}")
LLM_MODEL = PROVIDERS[LLM_PROVIDER]["model"]
# Defaults match docker-compose.yml.
DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://thesis:thesis@127.0.0.1:5432/thesis")
REDIS_URL = os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0")
AAVE_PRESTATE_RPC_URL = os.environ.get("AAVE_PRESTATE_RPC_URL", "")
LLMLINGUA2_MODEL_PATH = os.environ.get("LLMLINGUA2_MODEL_PATH", "").strip()
KALSHI_RESEARCH_EXPORT = os.environ.get("KALSHI_RESEARCH_EXPORT", "").strip()

"""
大模型分析服务。

业务模块不要自己拼接口地址。调用 run_skill，并使用自己的提示词。
复盘打开后，策略优化也可以手动请模型建议下一轮搜哪里。密钥不从这里导出。
"""

from src.llm.errors import LlmError
from src.llm.service import run_skill
from src.llm.settings import settings_from_cfg

__all__ = ["LlmError", "run_skill", "settings_from_cfg"]

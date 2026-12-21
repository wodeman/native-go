"""支持通过 ``python -m native_agent`` 启动 native-go。"""

import argparse
from pathlib import Path

from native_agent.adapters.cli.main import main
from native_agent.config import ConfigError


def _parse_arguments() -> argparse.Namespace:
    """解析 native-go 命令行启动参数。"""
    parser = argparse.ArgumentParser(description="启动 native-go 交互会话")
    parser.add_argument(
        "--config",
        type=Path,
        help="指定 TOML 运行配置文件，默认读取工作区下的 native-go.toml",
    )
    return parser.parse_args()


if __name__ == "__main__":
    arguments = _parse_arguments()
    try:
        main(arguments.config)
    except ConfigError as error:
        raise SystemExit(f"配置错误：{error}") from error

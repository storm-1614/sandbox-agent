"""让 pytest 直接运行时也能从仓库根目录导入模块。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

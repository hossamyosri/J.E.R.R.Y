# ================================================================
# Dear Developer,
#
# Congratulations!
# You've reached the most dangerous part of the project.
#
# Before editing this code, remember:
#
#   • ChatGPT may become confused.
#   • Claude may apologize.
#   • Gemini may hallucinate.
#   • GitHub Copilot may confidently make it worse.
#
# The code works.
# Leave it alone unless you completely understand it.
#
# If you don't...
# Future You will hate Present You.
#
# total_hours_wasted_here += 82.8
# ================================================================


import subprocess
import sys
import platform
from pathlib import Path

from core.log_setup import get_logger
from config.identity import get_assistant_name

logger = get_logger(__name__)

logger.info("Installing requirements...")
subprocess.run([sys.executable, "-m", "pip", "install", "-r", "requirements.txt"], check=True)

logger.info("Installing Playwright browsers...")
subprocess.run([sys.executable, "-m", "playwright", "install"], check=True)

if platform.system() == "Windows":
    try:
        import win32com.client  # noqa: F401
    except ImportError:
        postinstall = Path(sys.executable).parent / "Scripts" / "pywin32_postinstall.py"
        logger.warning(
            "pywin32 did not install correctly - desktop shortcut creation "
            "will fall back to a slower method that may not work on this machine. "
            "Try fixing it manually with: "
            '"%s" -m pip install --force-reinstall pywin32 '
            '"%s" "%s" -install',
            sys.executable, sys.executable, postinstall,
        )

logger.info("Setup complete! Run 'python main.py' to start %s.", get_assistant_name())


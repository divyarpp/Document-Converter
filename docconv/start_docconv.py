r"""start_docconv.py - the starting point of DocConv.exe.

    DocConv.exe              opens the window
    DocConv.exe --selftest   checks that everything works on this computer

DocConv.exe has no black window, so error details go to a log file instead:
    %LOCALAPPDATA%\DocConv\error_log.txt
(program messages only, never the text of your documents).

On your own laptop you can still start DocConv with  python run_app.py
"""

import sys


def main() -> int:
    if sys.stdout is None or sys.stderr is None:      # DocConv.exe: no black window
        from docconv.errorlog import use_log_file
        use_log_file()
    if "--selftest" in sys.argv[1:]:
        from docconv.selftest import run
        return run()
    from docconv.app import main as open_window
    open_window()
    return 0


if __name__ == "__main__":
    sys.exit(main())

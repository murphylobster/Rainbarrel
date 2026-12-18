import argparse
import sys


def pick_folder_dialog() -> None:
    """Show the native folder picker and print the chosen path (run as a child process)."""
    import tkinter as tk
    from tkinter import filedialog

    title = sys.argv[-1] if len(sys.argv) > 1 else "Choose a folder"
    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
    except Exception:
        pass
    root.update()
    path = filedialog.askdirectory(title=title, mustexist=True)
    print(path or "")


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "--pick-folder":
        pick_folder_dialog()
        return
    ap = argparse.ArgumentParser(prog="rainbarrel", description="Photo backup to an external drive")
    ap.add_argument("--browser", action="store_true",
                    help="use the web browser instead of the app window (runs until Quit or Ctrl+C)")
    ap.add_argument("--port", type=int, default=0, help="browser mode: port to listen on")
    ap.add_argument("--no-browser", action="store_true", help="browser mode: don't open the browser")
    args = ap.parse_args()
    if args.browser:
        from .server import serve

        serve(args.port, open_browser=not args.no_browser)
    else:
        from .desktop import run

        run()


if __name__ == "__main__":
    main()

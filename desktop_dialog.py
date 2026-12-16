"""Run native file dialogs in their own GUI process."""

import json
import sys
import tkinter as tk
from tkinter import filedialog


def main():
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        if sys.argv[1] == "open":
            path = filedialog.askopenfilename(parent=root, title="Choose a local media file")
        else:
            name, extension = sys.argv[2:]
            path = filedialog.asksaveasfilename(parent=root, title="Save converted file as", initialfile=name,
                                                defaultextension=extension, filetypes=[(extension.upper()[1:], "*" + extension)],
                                                confirmoverwrite=True)
        print(json.dumps(path or ""), flush=True)
    finally:
        root.destroy()


if __name__ == "__main__":
    main()

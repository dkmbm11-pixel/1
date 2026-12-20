from __future__ import annotations

import importlib
import importlib.metadata
import os
import platform
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
lines = []

def report(label, ok, detail=""):
    status = "OK" if ok else "FAIL"
    line = f"[{status}] {label}" + (f": {detail}" if detail else "")
    lines.append(line)
    print(line)

def main():
    print("LIGHTSHOT GITHUB - ENVIRONMENT CHECK")
    print("=" * 54)
    report("Operating system", os.name == "nt", platform.platform())
    report("Python >= 3.10", sys.version_info >= (3, 10), sys.version.replace("\n", " "))
    if sys.version_info < (3, 10):
        report("Kết luận", False, "Cần Python 3.10 trở lên.")
    
    packages = {
        "mss": "mss",
        "Pillow": "PIL",
        "pynput": "pynput",
        "requests": "requests",
        "keyring": "keyring",
    }
    for package, module in packages.items():
        try:
            imported = importlib.import_module(module)
            try:
                version = importlib.metadata.version(package)
            except importlib.metadata.PackageNotFoundError:
                version = getattr(imported, "__version__", "unknown")
            report(f"Import {package}", True, version)
        except Exception as exc:
            report(f"Import {package}", False, f"{type(exc).__name__}: {exc}")

    try:
        import tkinter as tk
        from tkinter import ttk
        root = tk.Tk()
        root.withdraw()
        ttk.Label(root, text="Lightshot").pack()
        root.update_idletasks()
        root.destroy()
        report("Tkinter GUI", True, "Tạo và huỷ cửa sổ thành công")
    except Exception as exc:
        report("Tkinter GUI", False, f"{type(exc).__name__}: {exc}")

    try:
        import mss
        with mss.mss() as screen:
            monitor = screen.monitors[0]
            shot = screen.grab(monitor)
            report("Screen capture", True, f"{monitor['width']}x{monitor['height']}, {len(shot.rgb)} bytes")
    except Exception as exc:
        report("Screen capture", False, f"{type(exc).__name__}: {exc}")

    try:
        from pynput import keyboard
        print_key = getattr(keyboard.Key, "print_screen", None)
        report("pynput PrintScreen key", print_key is not None, repr(print_key))
    except Exception as exc:
        report("pynput keyboard", False, f"{type(exc).__name__}: {exc}")

    if os.name == "nt":
        try:
            import win32clipboard  # noqa: F401
            report("pywin32 clipboard", True, "Đã import win32clipboard")
        except Exception as exc:
            report("pywin32 clipboard", False, f"{type(exc).__name__}: {exc}")

    try:
        import keyring
        backend = keyring.get_keyring()
        report("Credential Manager backend", True, f"{type(backend).__module__}.{type(backend).__name__}")
    except Exception as exc:
        report("Credential Manager backend", False, f"{type(exc).__name__}: {exc}")

    failures = [line for line in lines if line.startswith("[FAIL]")]
    report("Overall result", not failures, f"{len(failures)} lỗi" if failures else "Các kiểm tra cơ bản đều đạt")
    output = ROOT / "diagnostic.txt"
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\nDa luu ket qua tai:", output)
    input("\nNhan Enter de dong cua so nay...")

if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        input("\nDiagnostic gap loi. Nhan Enter de dong...")

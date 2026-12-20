from __future__ import annotations

import base64
import io
import json
import math
import os
import sys
import threading
import webbrowser
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import keyring
import mss
import requests
import tkinter as tk
from PIL import Image, ImageDraw, ImageFont, ImageTk
from pynput import keyboard
from tkinter import colorchooser, filedialog, messagebox, simpledialog, ttk

APP = "Lightshot GitHub"
SERVICE = "LightshotGitHub"
TOKEN_NAME = "github-token"
DEFAULT_REPO = "dkmbm11-pixel/1"
DEFAULT_BRANCH = "main"
DEFAULT_DIR = "screenshots/lightshot"
IS_WINDOWS = os.name == "nt"
DATA_DIR = Path(os.environ.get("APPDATA", Path.home())) / APP
DATA_DIR.mkdir(parents=True, exist_ok=True)
CONFIG_FILE = DATA_DIR / "settings.json"
NUMBER_FILE = DATA_DIR / "next_image_number.txt"
NUMBER_LOCK = threading.Lock()


def normalize_upload_dir(value):
    """Prevent legacy year/month paths from being reused for GitHub uploads."""
    folder = str(value if value is not None else DEFAULT_DIR).replace("\\", "/").strip("/")
    parts = [part for part in folder.split("/") if part]
    for index, part in enumerate(parts[:-2]):
        year = parts[index + 1]
        month = parts[index + 2]
        if (part.lower() == "screenshots"
                and len(year) == 4 and year.isdigit()
                and month.isdigit() and 1 <= int(month) <= 12):
            return DEFAULT_DIR
    lowered = folder.lower()
    if "screenshots" in lowered and any(
            token in lowered for token in ("%y", "%m", "{year}", "{month}", "yyyy")):
        return DEFAULT_DIR
    return folder

def peek_image_number():
    """Read the next screenshot number without consuming it."""
    output_dir = Path.home() / "Pictures" / APP
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        next_number = int(NUMBER_FILE.read_text(encoding="utf-8").strip())
        if next_number < 1:
            raise ValueError("Invalid image counter")
    except (OSError, ValueError):
        existing = []
        for item in output_dir.iterdir():
            if item.is_file() and item.suffix.lower() in {".png", ".jpg", ".jpeg"}:
                if item.stem.isdigit():
                    existing.append(int(item.stem))
        next_number = max(existing, default=0) + 1

    while any((output_dir / f"{next_number}{ext}").exists()
              for ext in (".png", ".jpg", ".jpeg")):
        next_number += 1
    return next_number


def reserve_image_number():
    """Consume and persist the next screenshot number."""
    with NUMBER_LOCK:
        next_number = peek_image_number()
        temporary = NUMBER_FILE.with_suffix(".tmp")
        temporary.write_text(str(next_number + 1), encoding="utf-8")
        temporary.replace(NUMBER_FILE)
        return next_number


def read_config():
    cfg = {
        "repository": DEFAULT_REPO,
        "branch": DEFAULT_BRANCH,
        "upload_dir": DEFAULT_DIR,
        "run_in_tray": False,
        "start_with_windows": False,
    }
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for key in ("repository", "branch", "upload_dir"):
                if key in data:
                    cfg[key] = str(data[key])
            for key in ("run_in_tray", "start_with_windows"):
                if key in data:
                    cfg[key] = bool(data[key])
    except (OSError, ValueError):
        pass

    previous_upload_dir = cfg.get("upload_dir", DEFAULT_DIR)
    cfg["upload_dir"] = normalize_upload_dir(previous_upload_dir)
    if cfg["upload_dir"] != previous_upload_dir:
        try:
            write_config(cfg)
        except OSError:
            pass
    return cfg


def write_config(cfg):
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def set_windows_startup(enabled):
    """Add or remove the per-user Windows Run registry entry."""
    if not IS_WINDOWS:
        if enabled:
            raise RuntimeError("Tùy chọn khởi động cùng Windows chỉ hỗ trợ Windows.")
        return

    import winreg

    run_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, run_path) as key:
        if enabled:
            if getattr(sys, "frozen", False):
                command = f'"{Path(sys.executable).resolve()}"'
            else:
                command = f'"{Path(sys.executable).resolve()}" "{Path(__file__).resolve()}"'
            winreg.SetValueEx(key, "LightshotGitHub", 0, winreg.REG_SZ, command)
        else:
            try:
                winreg.DeleteValue(key, "LightshotGitHub")
            except FileNotFoundError:
                pass


def get_token():
    try:
        return keyring.get_password(SERVICE, TOKEN_NAME)
    except Exception:
        return None


def set_token(value):
    keyring.set_password(SERVICE, TOKEN_NAME, value)


def delete_token():
    try:
        keyring.delete_password(SERVICE, TOKEN_NAME)
    except keyring.errors.PasswordDeleteError:
        pass


def upload_image(image, cfg, image_number):
    token = get_token()
    if not token:
        raise RuntimeError("Chưa lưu GitHub token. Mở Cài đặt GitHub trước.")
    repo = cfg["repository"].strip()
    if repo.count("/") != 1 or not all(repo.split("/")):
        raise RuntimeError("Repository phải có dạng owner/name.")
    owner, name = repo.split("/", 1)
    folder = normalize_upload_dir(cfg.get("upload_dir", DEFAULT_DIR))
    if ".." in folder.split("/"):
        raise RuntimeError("Thư mục upload không hợp lệ.")
    filename = f"{image_number}.png"
    path = f"{folder}/{filename}" if folder else filename
    url = f"https://api.github.com/repos/{owner}/{name}/contents/{quote(path, safe='/')}"
    buf = io.BytesIO()
    image.convert("RGB").save(buf, format="PNG", optimize=True)
    payload = {
        "message": f"Upload screenshot {filename}",
        "content": base64.b64encode(buf.getvalue()).decode("ascii"),
        "branch": cfg.get("branch", DEFAULT_BRANCH).strip() or DEFAULT_BRANCH,
    }
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Lightshot-GitHub-Desktop",
    }
    try:
        response = requests.put(url, headers=headers, json=payload, timeout=(10, 45))
    except requests.RequestException as exc:
        raise RuntimeError(f"Không kết nối được GitHub: {exc}") from exc
    if response.status_code not in (200, 201):
        try:
            detail = response.json().get("message", response.text)
        except ValueError:
            detail = response.text
        hint = {
            401: "Token sai hoặc hết hạn.",
            403: "Token cần quyền Contents: Read and write.",
            404: "Không tìm thấy repository/branch hoặc token không có quyền truy cập.",
        }.get(response.status_code, "")
        raise RuntimeError(f"GitHub HTTP {response.status_code}: {hint} {detail}")
    result = response.json()
    link = result.get("content", {}).get("html_url")
    if not link:
        raise RuntimeError("GitHub không trả về URL ảnh.")
    return link



def github_image_api_context(cfg):
    token = get_token()
    if not token:
        raise RuntimeError("Chưa lưu GitHub token. Mở Cài đặt GitHub để lưu token trước.")

    repo = str(cfg.get("repository", DEFAULT_REPO)).strip()
    if repo.count("/") != 1 or not all(repo.split("/")):
        raise RuntimeError("Repository phải có dạng owner/name.")
    owner, name = repo.split("/", 1)
    branch = str(cfg.get("branch", DEFAULT_BRANCH)).strip() or DEFAULT_BRANCH
    folder = normalize_upload_dir(cfg.get("upload_dir", DEFAULT_DIR))
    if ".." in folder.split("/"):
        raise RuntimeError("Thư mục ảnh GitHub không hợp lệ.")

    base = f"https://api.github.com/repos/{owner}/{name}/contents"
    url = f"{base}/{quote(folder, safe='/')}" if folder else base
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Lightshot-GitHub-Desktop",
    }
    return url, branch, headers


def github_error_message(response):
    try:
        detail = response.json().get("message", response.text)
    except (ValueError, AttributeError):
        detail = response.text
    hint = {
        401: "Token sai hoặc hết hạn.",
        403: "Token cần quyền Contents: Read and write.",
        404: "Không tìm thấy repository/thư mục/branch hoặc token không có quyền truy cập.",
    }.get(response.status_code, "")
    return f"GitHub HTTP {response.status_code}: {hint} {detail}".strip()


def list_github_images(cfg):
    """List image files directly inside the configured GitHub upload folder."""
    url, branch, headers = github_image_api_context(cfg)
    try:
        response = requests.get(url, headers=headers, params={"ref": branch}, timeout=(10, 45))
    except requests.RequestException as exc:
        raise RuntimeError(f"Không kết nối được GitHub: {exc}") from exc
    if response.status_code != 200:
        raise RuntimeError(github_error_message(response))

    try:
        contents = response.json()
    except ValueError as exc:
        raise RuntimeError("GitHub trả về dữ liệu thư mục không hợp lệ.") from exc
    if not isinstance(contents, list):
        raise RuntimeError("Đường dẫn upload trên GitHub không phải là một thư mục.")

    allowed = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
    images = []
    for item in contents:
        if item.get("type") != "file":
            continue
        name = str(item.get("name", ""))
        if Path(name).suffix.lower() not in allowed:
            continue
        images.append({
            "name": name,
            "path": item.get("path", name),
            "sha": item.get("sha"),
            "size": int(item.get("size") or 0),
            "html_url": item.get("html_url", ""),
        })
    images.sort(key=lambda item: item["name"].lower())
    return images


def delete_github_images(cfg, images):
    """Delete the supplied GitHub image entries one by one using their blob SHAs."""
    url, branch, headers = github_image_api_context(cfg)
    deleted = []
    failed = []
    for item in images:
        path = str(item.get("path", ""))
        sha = item.get("sha")
        if not path or not sha:
            failed.append((item.get("name", path or "(không rõ tên)"),
                           "Thiếu đường dẫn hoặc SHA của file."))
            continue
        file_url = f"{url.split('/contents', 1)[0]}/contents/{quote(path, safe='/')}"
        payload = {
            "message": f"Delete screenshot {item.get('name', path)}",
            "sha": sha,
            "branch": branch,
        }
        try:
            response = requests.delete(file_url, headers=headers, json=payload, timeout=(10, 45))
        except requests.RequestException as exc:
            failed.append((item.get("name", path), str(exc)))
            continue
        if response.status_code == 200:
            deleted.append(item.get("name", path))
        else:
            failed.append((item.get("name", path), github_error_message(response)))
    return deleted, failed

def copy_image(image):
    if not IS_WINDOWS:
        raise RuntimeError("Copy ảnh vào clipboard hiện chỉ hỗ trợ Windows.")
    try:
        import win32clipboard
        import win32con
    except ImportError as exc:
        raise RuntimeError("Thiếu pywin32. Chạy INSTALL_AND_RUN.bat để cài thư viện.") from exc
    data = io.BytesIO()
    image.convert("RGB").save(data, "BMP")
    win32clipboard.OpenClipboard()
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32con.CF_DIB, data.getvalue()[14:])
    finally:
        win32clipboard.CloseClipboard()


def font_for(size):
    if IS_WINDOWS:
        for path in (r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\segoeui.ttf"):
            try:
                return ImageFont.truetype(path, size=max(10, size))
            except OSError:
                pass
    try:
        return ImageFont.truetype("DejaVuSans.ttf", size=max(10, size))
    except OSError:
        return ImageFont.load_default()


class Settings(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.title("Cài đặt GitHub")
        self.resizable(False, False)
        self.transient(app.root)
        self.grab_set()
        cfg = app.cfg
        frame = ttk.Frame(self, padding=16)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(1, weight=1)
        self.repo = tk.StringVar(value=cfg["repository"])
        self.branch = tk.StringVar(value=cfg["branch"])
        self.folder = tk.StringVar(value=cfg["upload_dir"])
        self.token = tk.StringVar()
        self.run_in_tray = tk.BooleanVar(value=bool(cfg.get("run_in_tray", False)))
        self.start_with_windows = tk.BooleanVar(value=bool(cfg.get("start_with_windows", False)))
        fields = [
            ("Repository (owner/name)", self.repo),
            ("Branch", self.branch),
            ("Thư mục lưu trên GitHub", self.folder),
        ]
        for row, (label, variable) in enumerate(fields):
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=5)
            ttk.Entry(frame, textvariable=variable, width=38).grid(row=row, column=1, sticky="ew", pady=5)
        ttk.Label(frame, text="GitHub token").grid(row=3, column=0, sticky="w", padx=(0, 12), pady=5)
        ttk.Entry(frame, textvariable=self.token, show="•", width=38).grid(row=3, column=1, sticky="ew", pady=5)
        ttk.Label(frame, text="Token được lưu trong Windows Credential Manager, không ghi vào source code.",
                  foreground="#555", wraplength=420).grid(row=4, column=0, columnspan=2, sticky="w", pady=(3, 8))
        ttk.Checkbutton(
            frame,
            text="Chạy ẩn dưới System Tray (đóng cửa sổ chính để ẩn)",
            variable=self.run_in_tray,
        ).grid(row=5, column=0, columnspan=2, sticky="w", pady=3)
        ttk.Checkbutton(
            frame,
            text="Khởi động cùng Windows",
            variable=self.start_with_windows,
        ).grid(row=6, column=0, columnspan=2, sticky="w", pady=3)
        ttk.Label(
            frame,
            text="Khi chạy ẩn, dùng biểu tượng khay hệ thống để mở lại, chụp vùng hoặc thoát.",
            foreground="#555",
            wraplength=420,
        ).grid(row=7, column=0, columnspan=2, sticky="w", pady=(2, 10))
        buttons = ttk.Frame(frame)
        buttons.grid(row=8, column=0, columnspan=2, sticky="e")
        ttk.Button(buttons, text="Xoá token", command=self.clear_token).pack(side="left", padx=4)
        ttk.Button(buttons, text="Huỷ", command=self.destroy).pack(side="left", padx=4)
        ttk.Button(buttons, text="Lưu", command=self.save).pack(side="left", padx=4)

    def save(self):
        repo = self.repo.get().strip()
        folder = normalize_upload_dir(self.folder.get())
        if repo.count("/") != 1 or not all(repo.split("/")):
            messagebox.showerror("Cấu hình", "Repository phải có dạng owner/name.", parent=self)
            return
        if ".." in folder.split("/"):
            messagebox.showerror("Cấu hình", "Thư mục upload không hợp lệ.", parent=self)
            return
        try:
            if self.token.get().strip():
                set_token(self.token.get().strip())
            new_cfg = {
                "repository": repo,
                "branch": self.branch.get().strip() or DEFAULT_BRANCH,
                "upload_dir": folder,
                "run_in_tray": bool(self.run_in_tray.get()),
                "start_with_windows": bool(self.start_with_windows.get()),
            }
            if new_cfg["run_in_tray"]:
                self.app.ensure_tray_icon()
            set_windows_startup(new_cfg["start_with_windows"])
            write_config(new_cfg)
            self.app.cfg = new_cfg
            if not new_cfg["run_in_tray"]:
                self.app.stop_tray_icon()
                self.app.hidden_to_tray = False
            self.app.refresh_status()
            self.destroy()
        except Exception as exc:
            messagebox.showerror("Không lưu được", str(exc), parent=self)

    def clear_token(self):
        if messagebox.askyesno("Xoá token", "Xoá token đã lưu trên máy này?", parent=self):
            try:
                delete_token()
                self.token.set("")
                self.app.refresh_status()
            except Exception as exc:
                messagebox.showerror("Lỗi", str(exc), parent=self)


class CaptureOverlay:
    def __init__(self, app):
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        with mss.mss() as sct:
            monitor = sct.monitors[0]
            self.left, self.top = monitor["left"], monitor["top"]
            self.image = Image.frombytes("RGB", (monitor["width"], monitor["height"]), sct.grab(monitor).rgb)
        w, h = self.image.size
        self.win.geometry(f"{w}x{h}{self.left:+d}{self.top:+d}")
        self.canvas = tk.Canvas(self.win, width=w, height=h, highlightthickness=0, cursor="crosshair")
        self.canvas.pack(fill="both", expand=True)
        self.photo = ImageTk.PhotoImage(self.image)
        self.canvas.create_image(0, 0, image=self.photo, anchor="nw")
        self.canvas.create_rectangle(0, 0, w, h, fill="#111", stipple="gray50", outline="")
        self.canvas.create_rectangle(w // 2 - 245, 16, w // 2 + 245, 54, fill="#171717", outline="white")
        self.canvas.create_text(w // 2, 35, text="KÉO ĐỂ CHỌN VÙNG  ·  ENTER chụp  ·  ESC huỷ",
                                fill="white", font=("Segoe UI", 12, "bold"))
        self.start = None
        self.rect = None
        self.selection = None
        self.closed = False
        self.canvas.bind("<ButtonPress-1>", self.press)
        self.canvas.bind("<B1-Motion>", self.move)
        self.canvas.bind("<ButtonRelease-1>", self.release)
        self.win.bind("<Escape>", lambda _e: self.cancel())
        self.win.bind("<Return>", lambda _e: self.finish())
        self.win.bind("<Control-a>", lambda _e: self.select_all())
        self.win.focus_force()

    def press(self, event):
        self.start = (event.x, event.y)
        if self.rect:
            self.canvas.delete(self.rect)
        self.rect = self.canvas.create_rectangle(event.x, event.y, event.x, event.y,
                                                 outline="#ff3333", width=2)

    def move(self, event):
        if self.start and self.rect:
            self.canvas.coords(self.rect, self.start[0], self.start[1], event.x, event.y)

    def release(self, event):
        if not self.start:
            return
        x1, y1 = self.start
        left, right = sorted((x1, event.x))
        top, bottom = sorted((y1, event.y))
        if right - left >= 5 and bottom - top >= 5:
            self.selection = (left, top, right, bottom)
            self.finish()
        self.start = None

    def select_all(self):
        self.selection = (0, 0, self.image.width, self.image.height)
        self.finish()

    def finish(self):
        if self.closed or not self.selection:
            return
        crop = self.image.crop(self.selection)
        self.close()
        self.app.open_editor(crop)

    def close(self):
        self.closed = True
        try:
            self.win.destroy()
        except tk.TclError:
            pass
        self.app.overlay = None

    def cancel(self):
        self.close()
        self.app.show_main()


class Editor:
    def __init__(self, app, image):
        self.app = app
        self.image = image.convert("RGB")
        self.image_number = None
        self.tool = tk.StringVar(value="pen")
        self.color = "#ff3030"
        self.undo_stack = []
        self.start = None
        self.points = []
        self.preview = None
        self.scale = 1.0
        self.win = tk.Toplevel(app.root)
        self.win.title("Lightshot GitHub · Chỉnh sửa ảnh")
        self.win.geometry("1000x760")
        self.win.minsize(650, 430)
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        actions = ttk.Frame(self.win, padding=(8, 8, 8, 2))
        actions.pack(fill="x")
        ttk.Button(actions, text="Chụp lại", command=self.capture_again).pack(side="right", padx=3)
        ttk.Button(actions, text="Reset số ảnh", command=self.reset_sequence).pack(side="right", padx=3)
        ttk.Button(actions, text="Quản lý ảnh GitHub", command=self.open_github_manager).pack(side="right", padx=3)
        ttk.Button(actions, text="Upload GitHub", command=self.upload).pack(side="right", padx=3)
        ttk.Button(actions, text="Copy ảnh", command=self.copy).pack(side="right", padx=3)
        ttk.Button(actions, text="Lưu ảnh", command=self.save).pack(side="right", padx=3)

        bar = ttk.Frame(self.win, padding=(8, 2, 8, 8))
        bar.pack(fill="x")
        for label, value in (("Bút", "pen"), ("Mũi tên", "arrow"), ("Khung", "rect"),
                             ("Elip", "ellipse"), ("Chữ", "text")):
            ttk.Radiobutton(bar, text=label, value=value, variable=self.tool).pack(side="left", padx=3)
        ttk.Button(bar, text="Màu", command=self.choose_color).pack(side="left", padx=(8, 3))
        ttk.Button(bar, text="Hoàn tác", command=self.undo).pack(side="left", padx=3)

        self.canvas = tk.Canvas(self.win, bg="#242424", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True, padx=8)
        self.canvas.bind("<Configure>", lambda _e: self.render())
        self.canvas.bind("<ButtonPress-1>", self.draw_start)
        self.canvas.bind("<B1-Motion>", self.draw_move)
        self.canvas.bind("<ButtonRelease-1>", self.draw_end)

        bottom = ttk.Frame(self.win, padding=8)
        bottom.pack(fill="x")
        self.status = tk.StringVar(value=f"{image.width} × {image.height} px")
        ttk.Label(bottom, textvariable=self.status).pack(side="left", fill="x", expand=True)
        self.win.bind("<Control-s>", lambda _e: self.save())
        self.win.bind("<Control-c>", lambda _e: self.copy())
        self.win.bind("<Control-z>", lambda _e: self.undo())
        self.win.after(120, self.render)

    def close(self):
        try:
            self.win.destroy()
        except tk.TclError:
            pass
        self.app.editor = None
        self.app.show_main()

    def capture_again(self):
        self.close()
        self.app.capture()

    def render(self):
        if not self.win.winfo_exists():
            return
        aw = max(100, self.canvas.winfo_width() - 20)
        ah = max(100, self.canvas.winfo_height() - 20)
        self.scale = min(1.0, aw / self.image.width, ah / self.image.height)
        size = (max(1, int(self.image.width * self.scale)), max(1, int(self.image.height * self.scale)))
        preview = self.image.resize(size, Image.Resampling.LANCZOS)
        self.photo = ImageTk.PhotoImage(preview)
        self.canvas.delete("all")
        self.canvas.create_image(10, 10, image=self.photo, anchor="nw")

    def point(self, event):
        return (max(0, min(self.image.width - 1, (event.x - 10) / self.scale)),
                max(0, min(self.image.height - 1, (event.y - 10) / self.scale)))

    def choose_color(self):
        picked = colorchooser.askcolor(color=self.color, parent=self.win)
        if picked and picked[1]:
            self.color = picked[1]

    def draw_start(self, event):
        p = self.point(event)
        if self.tool.get() == "text":
            text = simpledialog.askstring("Chèn chữ", "Nhập nội dung chú thích:", parent=self.win)
            if text:
                self.undo_stack.append(self.image.copy())
                draw = ImageDraw.Draw(self.image)
                draw.text(p, text, font=font_for(max(18, int(26 / max(self.scale, .1)))),
                          fill=self.color, stroke_width=1, stroke_fill="#111")
                self.render()
            return
        self.start = p
        self.points = [p]

    def draw_move(self, event):
        if not self.start:
            return
        p = self.point(event)
        mode = self.tool.get()
        if mode == "pen":
            self.points.append(p)
        if self.preview:
            self.canvas.delete(self.preview)
        x1, y1 = self.start[0] * self.scale + 10, self.start[1] * self.scale + 10
        x2, y2 = p[0] * self.scale + 10, p[1] * self.scale + 10
        if mode == "pen":
            coords = [v for pt in self.points for v in (pt[0] * self.scale + 10, pt[1] * self.scale + 10)]
            self.preview = self.canvas.create_line(*coords, fill=self.color, width=2, smooth=True)
        elif mode == "rect":
            self.preview = self.canvas.create_rectangle(x1, y1, x2, y2, outline=self.color, width=2)
        elif mode == "ellipse":
            self.preview = self.canvas.create_oval(x1, y1, x2, y2, outline=self.color, width=2)
        elif mode == "arrow":
            self.preview = self.canvas.create_line(x1, y1, x2, y2, fill=self.color, width=2,
                                                   arrow=tk.LAST, arrowshape=(12, 15, 6))

    def draw_end(self, event):
        if not self.start:
            return
        start, end, mode = self.start, self.point(event), self.tool.get()
        self.start = None
        if self.preview:
            self.canvas.delete(self.preview)
            self.preview = None
        self.undo_stack.append(self.image.copy())
        if len(self.undo_stack) > 20:
            self.undo_stack.pop(0)
        width = max(3, int(4 / max(self.scale, .1)))
        draw = ImageDraw.Draw(self.image)
        x1, y1 = start
        x2, y2 = end
        if mode == "pen":
            if len(self.points) == 1:
                self.points.append(end)
            draw.line(self.points, fill=self.color, width=width, joint="curve")
        elif mode == "rect":
            draw.rectangle((x1, y1, x2, y2), outline=self.color, width=width)
        elif mode == "ellipse":
            draw.ellipse((x1, y1, x2, y2), outline=self.color, width=width)
        elif mode == "arrow":
            draw.line((x1, y1, x2, y2), fill=self.color, width=width)
            angle = math.atan2(y2 - y1, x2 - x1)
            head = max(14, int(18 / max(self.scale, .1)))
            spread = math.radians(28)
            a = (x2 - head * math.cos(angle - spread), y2 - head * math.sin(angle - spread))
            b = (x2 - head * math.cos(angle + spread), y2 - head * math.sin(angle + spread))
            draw.polygon([(x2, y2), a, b], fill=self.color)
        self.render()

    def undo(self):
        if self.undo_stack:
            self.image = self.undo_stack.pop()
            self.render()

    def reset_sequence(self):
        confirmed = messagebox.askyesno(
            "Reset số ảnh",
            "Đặt lại bộ đếm tên ảnh từ 1?\n\n"
            "Tool sẽ bỏ qua các số đã tồn tại trong thư mục Pictures\\Lightshot GitHub. "
            "Các ảnh đã có trên GitHub không được tự kiểm tra; nếu trùng tên, upload có thể thất bại.\n\n"
            "Số của ảnh đang chỉnh sửa cũng sẽ được cấp lại khi lưu hoặc upload tiếp.",
            parent=self.win,
        )
        if not confirmed:
            return
        try:
            with NUMBER_LOCK:
                NUMBER_FILE.write_text("1", encoding="utf-8")
                next_number = peek_image_number()
                temporary = NUMBER_FILE.with_suffix(".tmp")
                temporary.write_text(str(next_number), encoding="utf-8")
                temporary.replace(NUMBER_FILE)
            self.image_number = None
            self.status.set(f"Đã reset bộ đếm. Số ảnh tiếp theo: {next_number}")
            messagebox.showinfo(
                "Đã reset",
                f"Bộ đếm đã được đặt lại. Ảnh tiếp theo sẽ dùng số {next_number}.",
                parent=self.win,
            )
        except OSError as exc:
            messagebox.showerror("Không reset được", str(exc), parent=self.win)

    def open_github_manager(self):
        GitHubImageManager(self)

    def ensure_image_number(self):
        if self.image_number is None:
            self.image_number = reserve_image_number()
            self.status.set(f"Ảnh {self.image_number} · {self.image.width} × {self.image.height} px")
        return self.image_number

    def save(self):
        folder = Path.home() / "Pictures" / APP
        folder.mkdir(parents=True, exist_ok=True)
        default = f"{peek_image_number()}.png"
        selected_path = filedialog.asksaveasfilename(parent=self.win, initialdir=str(folder), initialfile=default,
                                                     defaultextension=".png",
                                                     filetypes=[("PNG", "*.png"), ("JPEG", "*.jpg;*.jpeg")])
        if selected_path:
            number = self.ensure_image_number()
            selected = Path(selected_path)
            suffix = selected.suffix.lower()
            if suffix not in {".png", ".jpg", ".jpeg"}:
                suffix = ".png"
            path = selected.with_name(f"{number}{suffix}")
            try:
                self.image.save(path)
                self.status.set(f"Đã lưu ảnh {number}: {path}")
            except OSError as exc:
                messagebox.showerror("Lỗi lưu ảnh", str(exc), parent=self.win)

    def copy(self):
        try:
            copy_image(self.image)
            self.status.set("Đã copy ảnh. Có thể Ctrl+V để dán.")
        except Exception as exc:
            messagebox.showerror("Không copy được", str(exc), parent=self.win)

    def upload(self):
        if not get_token():
            messagebox.showwarning("Thiếu token", "Mở Cài đặt GitHub ở cửa sổ chính để lưu token.", parent=self.win)
            return
        number = self.ensure_image_number()
        self.status.set(f"Đang upload ảnh {number} lên GitHub…")
        def work():
            try:
                link = upload_image(self.image.copy(), self.app.cfg, number)
                self.win.after(0, lambda: self.upload_done(link, None))
            except Exception as exc:
                self.win.after(0, lambda msg=str(exc): self.upload_done("", msg))
        threading.Thread(target=work, daemon=True).start()

    def upload_done(self, link, error):
        if not self.win.winfo_exists():
            return
        if error:
            self.status.set("Upload thất bại.")
            messagebox.showerror("Upload GitHub thất bại", error, parent=self.win)
            return
        self.status.set("Upload thành công: " + link)
        if messagebox.askyesno("Upload thành công", f"{link}\n\nCopy link vào clipboard?", parent=self.win):
            self.win.clipboard_clear()
            self.win.clipboard_append(link)
            self.status.set("Đã copy link GitHub.")


class GitHubImageManager:
    def __init__(self, editor):
        self.editor = editor
        self.cfg = dict(editor.app.cfg)
        self.win = tk.Toplevel(editor.win)
        self.win.title("Quản lý ảnh GitHub")
        self.win.geometry("650x560")
        self.win.minsize(520, 380)
        self.win.transient(editor.win)

        header = ttk.Frame(self.win, padding=(12, 10, 12, 4))
        header.pack(fill="x")
        ttk.Label(header, text="ẢNH TRÊN GITHUB", font=("Segoe UI", 12, "bold")).pack(anchor="w")
        folder = normalize_upload_dir(self.cfg.get("upload_dir", DEFAULT_DIR))
        repo = self.cfg.get("repository", DEFAULT_REPO)
        branch = self.cfg.get("branch", DEFAULT_BRANCH)
        ttk.Label(
            header,
            text=f"{repo}  ·  {branch}  ·  {folder or '(thư mục gốc)'}",
            foreground="#666",
        ).pack(anchor="w", pady=(3, 5))

        select_bar = ttk.Frame(self.win, padding=(12, 4, 12, 4))
        select_bar.pack(fill="x")
        self.select_all_var = tk.IntVar(value=0)
        ttk.Checkbutton(
            select_bar, text="Tick chọn tất cả", variable=self.select_all_var,
            command=self.toggle_all,
        ).pack(side="left")

        list_wrap = ttk.Frame(self.win, padding=(12, 4, 12, 4))
        list_wrap.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(list_wrap, highlightthickness=0)
        scrollbar = ttk.Scrollbar(list_wrap, orient="vertical", command=self.canvas.yview)
        self.rows_frame = ttk.Frame(self.canvas)
        self.rows_window = self.canvas.create_window((0, 0), window=self.rows_frame, anchor="nw")
        self.canvas.configure(yscrollcommand=scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self.rows_frame.bind(
            "<Configure>",
            lambda _event: self.canvas.configure(scrollregion=self.canvas.bbox("all")),
        )
        self.canvas.bind(
            "<Configure>",
            lambda event: self.canvas.itemconfigure(self.rows_window, width=event.width),
        )

        self.status = tk.StringVar(value="Đang tải danh sách ảnh...")
        ttk.Label(self.win, textvariable=self.status, padding=(12, 4),
                  foreground="#555", wraplength=610).pack(fill="x")

        buttons = ttk.Frame(self.win, padding=(12, 6, 12, 12))
        buttons.pack(fill="x")
        self.reload_button = ttk.Button(buttons, text="Tải lại", command=self.reload)
        self.reload_button.pack(side="left", padx=(0, 5))
        self.selected_button = ttk.Button(
            buttons, text="Xóa ảnh đã tick", command=self.delete_selected,
        )
        self.selected_button.pack(side="right", padx=3)
        self.all_button = ttk.Button(
            buttons, text="Xóa toàn bộ ảnh", command=self.delete_all,
        )
        self.all_button.pack(side="right", padx=3)

        self.items = []
        self.check_vars = {}
        self.busy = False
        self.reload()

    def toggle_all(self):
        value = int(bool(self.select_all_var.get()))
        for _item, variable in self.check_vars.values():
            variable.set(value)

    def update_select_all(self):
        if not self.check_vars:
            self.select_all_var.set(0)
            return
        self.select_all_var.set(int(all(bool(variable.get())
                                        for _item, variable in self.check_vars.values())))

    def render_items(self):
        for child in self.rows_frame.winfo_children():
            child.destroy()
        self.check_vars.clear()
        if not self.items:
            ttk.Label(
                self.rows_frame,
                text="Không có ảnh trong thư mục GitHub này.",
                foreground="#666",
            ).pack(anchor="w", padx=8, pady=12)
            self.select_all_var.set(0)
            return

        for item in self.items:
            variable = tk.IntVar(value=0)
            self.check_vars[item["path"]] = (item, variable)
            size_kb = max(1, (item.get("size", 0) + 1023) // 1024)
            ttk.Checkbutton(
                self.rows_frame,
                text=f'{item["name"]}    ({size_kb} KB)',
                variable=variable,
                command=self.update_select_all,
            ).pack(anchor="w", fill="x", padx=5, pady=2)

    def set_busy(self, busy):
        self.busy = busy
        state = "disabled" if busy else "normal"
        for button in (self.reload_button, self.selected_button, self.all_button):
            button.configure(state=state)

    def reload(self):
        if self.busy or not self.win.winfo_exists():
            return
        self.set_busy(True)
        self.status.set("Đang tải danh sách ảnh từ GitHub...")
        threading.Thread(target=self._load_worker, daemon=True).start()

    def _load_worker(self):
        try:
            items = list_github_images(self.cfg)
            error = None
        except Exception as exc:
            items = []
            error = str(exc)
        try:
            self.win.after(0, lambda: self._load_done(items, error))
        except tk.TclError:
            pass

    def _load_done(self, items, error):
        if not self.win.winfo_exists():
            return
        self.set_busy(False)
        if error:
            self.items = []
            self.render_items()
            self.status.set("Không tải được danh sách ảnh.")
            messagebox.showerror("Lỗi tải ảnh GitHub", error, parent=self.win)
            return
        self.items = items
        self.render_items()
        self.status.set(f"Tìm thấy {len(items)} ảnh trong thư mục GitHub.")

    def selected_items(self):
        return [item for item, variable in self.check_vars.values() if variable.get()]

    def delete_selected(self):
        selected = self.selected_items()
        if not selected:
            messagebox.showinfo("Chưa chọn ảnh", "Tick ít nhất một ảnh cần xóa.", parent=self.win)
            return
        if not messagebox.askyesno(
            "Xác nhận xóa ảnh",
            f"Bạn chắc chắn muốn xóa {len(selected)} ảnh đã tick khỏi GitHub?\n\n"
            "Thao tác này không thể hoàn tác. Ảnh đã lưu trên máy tính không bị ảnh hưởng.",
            parent=self.win,
        ):
            return
        self.start_delete(selected)

    def delete_all(self):
        if not self.items:
            messagebox.showinfo("Không có ảnh", "Thư mục hiện không có ảnh để xóa.", parent=self.win)
            return
        if not messagebox.askyesno(
            "XÓA TOÀN BỘ ẢNH",
            f"Bạn sắp xóa TOÀN BỘ {len(self.items)} ảnh trong thư mục GitHub:\n"
            f"{normalize_upload_dir(self.cfg.get('upload_dir', DEFAULT_DIR))}\n\n"
            "Chỉ file ảnh trong thư mục này bị xóa; file khác và ảnh trên máy tính được giữ nguyên.\n"
            "Thao tác này không thể hoàn tác. Bạn có chắc chắn?",
            parent=self.win,
        ):
            return
        self.start_delete(list(self.items))

    def start_delete(self, selected):
        if self.busy:
            return
        self.set_busy(True)
        self.status.set(f"Đang xóa {len(selected)} ảnh trên GitHub...")
        threading.Thread(
            target=self._delete_worker, args=(list(selected),), daemon=True,
        ).start()

    def _delete_worker(self, selected):
        try:
            deleted, failed = delete_github_images(self.cfg, selected)
            error = None
        except Exception as exc:
            deleted, failed = [], []
            error = str(exc)
        try:
            self.win.after(
                0, lambda: self._delete_done(deleted, failed, error),
            )
        except tk.TclError:
            pass

    def _delete_done(self, deleted, failed, error):
        if not self.win.winfo_exists():
            return
        self.set_busy(False)
        if error:
            self.status.set("Quá trình xóa gặp lỗi.")
            messagebox.showerror("Lỗi xóa ảnh GitHub", error, parent=self.win)
            self.reload()
            return

        self.status.set(f"Đã xóa {len(deleted)} ảnh; thất bại {len(failed)} ảnh.")
        if failed:
            details = "\n".join(f"• {name}: {reason}" for name, reason in failed[:8])
            if len(failed) > 8:
                details += f"\n... và {len(failed) - 8} lỗi khác."
            messagebox.showwarning(
                "Xóa ảnh chưa hoàn tất",
                f"Đã xóa: {len(deleted)} ảnh\nThất bại: {len(failed)} ảnh\n\n{details}",
                parent=self.win,
            )
        else:
            messagebox.showinfo(
                "Đã xóa ảnh",
                f"Đã xóa thành công {len(deleted)} ảnh khỏi GitHub.",
                parent=self.win,
            )
        self.reload()


class LightshotApp:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title(APP)
        self.root.resizable(False, False)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.cfg = read_config()
        self.overlay = None
        self.editor = None
        self.listener = None
        self.pressed = set()
        self.tray_icon = None
        self.hidden_to_tray = False
        box = ttk.Frame(self.root, padding=18)
        box.pack(fill="both", expand=True)
        ttk.Label(box, text="LIGHTSHOT  ×  GITHUB", font=("Segoe UI", 15, "bold")).pack(anchor="w")
        ttk.Label(box, text="Chụp vùng · chú thích · copy · upload GitHub",
                  foreground="#555").pack(anchor="w", pady=(3, 14))
        ttk.Button(box, text="Chụp vùng màn hình  (Ctrl + Q)", command=self.capture).pack(fill="x", ipady=8)
        row = ttk.Frame(box)
        row.pack(fill="x", pady=8)
        ttk.Button(row, text="Cài đặt GitHub", command=lambda: Settings(self)).pack(side="left", expand=True, fill="x", padx=(0, 4))
        ttk.Button(row, text="Mở thư mục ảnh", command=self.open_folder).pack(side="left", expand=True, fill="x", padx=(4, 0))
        ttk.Separator(box).pack(fill="x", pady=(5, 8))
        self.status = tk.StringVar()
        ttk.Label(box, textvariable=self.status, wraplength=390, justify="left").pack(anchor="w")
        ttk.Label(box, text="Phím tắt: Ctrl + Q chụp vùng  ·  ESC huỷ chọn",
                  foreground="#666").pack(anchor="w", pady=(10, 0))
        self.root.geometry("430x230")
        self.refresh_status()
        self.start_hotkeys()
        if self.cfg.get("run_in_tray"):
            self.root.after(300, self.start_hidden_in_tray)

    def refresh_status(self):
        self.status.set(f"Repository: {self.cfg['repository']}\nGitHub token: {'đã lưu' if get_token() else 'chưa cấu hình'}")

    def open_folder(self):
        folder = Path.home() / "Pictures" / APP
        folder.mkdir(parents=True, exist_ok=True)
        if IS_WINDOWS:
            os.startfile(str(folder))
        else:
            webbrowser.open(folder.as_uri())

    def ensure_tray_icon(self):
        if self.tray_icon is not None:
            return
        if not IS_WINDOWS:
            raise RuntimeError("System Tray hiện chỉ được hỗ trợ trên Windows.")
        try:
            import pystray
        except ImportError as exc:
            raise RuntimeError("Thiếu pystray. Hãy cập nhật bản portable mới nhất hoặc cài thư viện pystray.") from exc

        icon_image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(icon_image)
        draw.rounded_rectangle((5, 5, 59, 59), radius=13, fill="#252a34", outline="#ffffff", width=2)
        draw.rectangle((17, 17, 47, 47), outline="#ff4545", width=4)
        draw.line((19, 42, 29, 31, 36, 37, 46, 23), fill="#ffffff", width=3)

        menu = pystray.Menu(
            pystray.MenuItem("Mở Lightshot", self._tray_open, default=True),
            pystray.MenuItem("Chụp vùng (Ctrl + Q)", self._tray_capture),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Thoát", self._tray_quit),
        )
        self.tray_icon = pystray.Icon("LightshotGitHub", icon_image, APP, menu)
        try:
            self.tray_icon.run_detached()
        except Exception:
            self.tray_icon = None
            raise

    def stop_tray_icon(self):
        if self.tray_icon is not None:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
            self.tray_icon = None

    def _tray_open(self, _icon, _item):
        try:
            self.root.after(0, lambda: self.show_main(force=True))
        except tk.TclError:
            pass

    def _tray_capture(self, _icon, _item):
        try:
            self.root.after(0, self.capture)
        except tk.TclError:
            pass

    def _tray_quit(self, _icon, _item):
        try:
            self.root.after(0, self.quit)
        except tk.TclError:
            pass

    def start_hidden_in_tray(self):
        try:
            self.ensure_tray_icon()
            self.hidden_to_tray = True
            self.root.withdraw()
        except Exception as exc:
            self.hidden_to_tray = False
            messagebox.showwarning(
                "Không thể chạy ẩn dưới System Tray",
                f"{exc}\\nỨng dụng sẽ mở cửa sổ chính thay thế.",
                parent=self.root,
            )

    def on_close(self):
        if self.cfg.get("run_in_tray"):
            try:
                self.ensure_tray_icon()
                self.hidden_to_tray = True
                self.root.withdraw()
            except Exception as exc:
                messagebox.showerror("System Tray", str(exc), parent=self.root)
        else:
            self.quit()

    def show_main(self, force=False):
        if self.root.winfo_exists() and self.overlay is None and self.editor is None:
            if self.hidden_to_tray and self.cfg.get("run_in_tray") and not force:
                self.root.withdraw()
                return
            self.hidden_to_tray = False
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()

    def capture(self):
        if self.overlay is not None or self.editor is not None:
            return
        try:
            self.root.withdraw()
            self.root.update_idletasks()
            self.overlay = CaptureOverlay(self)
        except Exception as exc:
            self.overlay = None
            self.show_main()
            messagebox.showerror("Không chụp được màn hình", str(exc), parent=self.root)

    def open_editor(self, image):
        self.editor = Editor(self, image)

    def start_hotkeys(self):
        def press(key):
            try:
                if key in (keyboard.Key.ctrl, keyboard.Key.ctrl_l, keyboard.Key.ctrl_r):
                    self.pressed.add("ctrl")
                elif key in (keyboard.Key.shift, keyboard.Key.shift_l, keyboard.Key.shift_r):
                    self.pressed.add("shift")
                elif isinstance(key, keyboard.KeyCode):
                    # Ctrl+Q opens the region-capture overlay.
                    char = (key.char or "").lower()
                    virtual_key = getattr(key, "vk", None)
                    if "ctrl" in self.pressed and (char == "q" or virtual_key == 0x51):
                        self.root.after(0, self.capture)
            except (tk.TclError, AttributeError):
                pass

        def release(key):
            if key in (keyboard.Key.ctrl, keyboard.Key.ctrl_l, keyboard.Key.ctrl_r):
                self.pressed.discard("ctrl")
            elif key in (keyboard.Key.shift, keyboard.Key.shift_l, keyboard.Key.shift_r):
                self.pressed.discard("shift")

        try:
            self.listener = keyboard.Listener(on_press=press, on_release=release)
            self.listener.daemon = True
            self.listener.start()
        except Exception as exc:
            self.status.set(f"Không bật được hotkey: {exc}\nVẫn dùng được nút chụp.")

    def quit(self):
        try:
            if self.listener:
                self.listener.stop()
            self.stop_tray_icon()
            self.root.destroy()
        except Exception:
            pass

    def run(self):
        self.root.mainloop()


def main():
    if IS_WINDOWS:
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                import ctypes
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass
    LightshotApp().run()


if __name__ == "__main__":
    main()

"""Janela Python da A.N.A."""

import argparse
import ctypes
import re
import sqlite3
import sys
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageDraw, ImageTk
from ana_engine import APP_NAME, BRAZIL, AnaEngine, Usage, get_display_usage, quota_remaining, usage_message
from ana_vault import VAULT
from ana_state import StateStore, state_path


ASSETS = Path(__file__).resolve().parents[1] / "Assets"
PORTRAIT = ASSETS / "Ana.png"
ICON = ASSETS / "Ana.ico"
BACKGROUND = "#101010"
PANEL = "#1d1d1d"
TEXT = "#ededed"
ACCENT = "#d6d6d6"
SECONDARY = "#b4b4b4"
TRACK = "#505050"
HOVER = "#686868"
DISABLED = "#909090"


class QuotaIndicator(tk.Frame):
    def __init__(self, parent, name, scale):
        super().__init__(parent, background=BACKGROUND)
        self.ring_size = round(32 * scale)
        self.ring = tk.Label(self, bg=BACKGROUND, borderwidth=0, padx=0, pady=0)
        self.ring.pack()
        tk.Label(self, text=name, bg=BACKGROUND, fg=SECONDARY, font=("Segoe UI", 9)).pack()
        self.percent = tk.Label(self, bg=BACKGROUND, fg=SECONDARY, font=("Segoe UI", 9))
        self.percent.pack()
        self.show_remaining(None)

    def show_remaining(self, remaining):
        supersample = 4
        size = self.ring_size * supersample
        image = Image.new("RGB", (size, size), BACKGROUND)
        draw = ImageDraw.Draw(image)
        inset = round(size / 8)
        bounds = (inset, inset, size - inset - 1, size - inset - 1)
        stroke = round(size * 3 / 32)
        draw.ellipse(bounds, outline=TRACK, width=stroke)
        if remaining == 100:
            draw.ellipse(bounds, outline=ACCENT, width=stroke)
        elif remaining:
            draw.arc(bounds, start=-90, end=-90 + 3.6 * remaining, fill=ACCENT, width=stroke)
        resized = image.resize((self.ring_size, self.ring_size), Image.Resampling.LANCZOS)
        self.ring_image = ImageTk.PhotoImage(resized, master=self)
        self.ring.configure(image=self.ring_image)
        self.percent.configure(text="—" if remaining is None else f"{remaining:g}%")


class AnaWindow:
    def __init__(self, root, test_vault=None):
        self.root = root
        self.attachment = None
        self.test_vault = test_vault
        self.state = StateStore(state_path() if test_vault is None else test_vault / ".friday-estado.sqlite3")
        self.engine = AnaEngine(work_enabled=True, state=self.state) if test_vault is None else AnaEngine(
            vault=test_vault, preference_file=test_vault / "Ana.Preferencias.json", work_enabled=True, state=self.state,
        )
        self.worker = ThreadPoolExecutor(max_workers=2)
        self.reply_job = None
        self.morning_due = None
        self.last_morning_check = None
        self.usage_job = None
        self.usage = Usage()
        self.usage_details_requested = False
        root.title(f"{APP_NAME} · Python" if test_vault is None else f"{APP_NAME} · Python · Cofre de teste")
        root.geometry("760x560")
        root.minsize(490, 340)
        root.configure(bg=BACKGROUND)
        scale = root.winfo_fpixels("1i") / 96
        if sys.platform == "win32":
            root.iconbitmap(default=str(ICON))
            root.update_idletasks()
            window = ctypes.windll.user32.GetParent(ctypes.c_void_p(root.winfo_id()))
            dark = ctypes.c_int(1)
            set_attribute = ctypes.windll.dwmapi.DwmSetWindowAttribute
            if set_attribute(ctypes.c_void_p(window), 20, ctypes.byref(dark), ctypes.sizeof(dark)):
                set_attribute(ctypes.c_void_p(window), 19, ctypes.byref(dark), ctypes.sizeof(dark))

        body = tk.Frame(root, bg=BACKGROUND, padx=18, pady=18)
        body.pack(fill=tk.BOTH, expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(1, weight=1)

        self.header = tk.Frame(body, bg=BACKGROUND)
        self.header.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        self.header.columnconfigure(2, weight=1)
        avatar_size = round(64 * scale)
        with Image.open(PORTRAIT) as source:
            avatar = source.convert("RGBA").resize((avatar_size, avatar_size), Image.Resampling.LANCZOS)
        self.avatar = ImageTk.PhotoImage(avatar, master=root)
        tk.Label(self.header, image=self.avatar, bg=BACKGROUND).grid(row=0, column=0, padx=(0, 12))
        tk.Label(
            self.header, text=APP_NAME, bg=BACKGROUND, fg=ACCENT,
            font=("Consolas", 20, "bold"),
        ).grid(row=0, column=1, sticky="w")
        self.quotas = []
        for column, name in enumerate(("5 h", "Semanal"), start=3):
            indicator = QuotaIndicator(self.header, name, scale)
            indicator.grid(row=0, column=column, sticky="ne", padx=(12, 0))
            for control in indicator.winfo_children():
                control.configure(cursor="hand2")
                control.bind("<Button-1>", self.show_usage)
            self.quotas.append(indicator)

        transcript = tk.Frame(body, bg=PANEL)
        transcript.grid(row=1, column=0, sticky="nsew", pady=(0, 12))
        self.history = tk.Text(
            transcript, bg=PANEL, fg=TEXT, font=("Consolas", 11), relief="flat",
            selectbackground=TRACK, selectforeground=TEXT,
            wrap="word", padx=12, pady=12, width=1, height=1,
        )
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure(
            "Ana.Vertical.TScrollbar", background=TRACK, troughcolor=PANEL,
            bordercolor=PANEL, lightcolor=TRACK, darkcolor=TRACK, arrowcolor=TEXT,
        )
        style.map("Ana.Vertical.TScrollbar", background=[("active", HOVER)])
        scrollbar = ttk.Scrollbar(transcript, command=self.history.yview, style="Ana.Vertical.TScrollbar")
        self.history.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.history.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.history.configure(state="disabled")
        self.history.tag_configure("assistente", foreground=ACCENT)
        self.history.tag_configure("usuario", foreground=SECONDARY)
        self.history.tag_configure("negrito", font=("Consolas", 11, "bold"))

        composer = tk.Frame(body, bg=BACKGROUND)
        composer.grid(row=2, column=0, sticky="ew")
        composer.columnconfigure(0, weight=1)
        self.entry = tk.Entry(
            composer, bg=PANEL, fg=TEXT, insertbackground=TEXT, font=("Consolas", 11),
            relief="flat", highlightthickness=1, highlightbackground=TRACK, highlightcolor=ACCENT,
            selectbackground=TRACK, selectforeground=TEXT,
        )
        self.entry.grid(row=0, column=0, sticky="ew", ipady=6)
        tk.Button(
            composer, text="＋ Anexar imagem", command=self.choose_image, bg=PANEL, fg=SECONDARY,
            activebackground=TRACK, activeforeground=TEXT, relief="flat", padx=10, pady=5,
        ).grid(row=0, column=1, padx=6)
        self.send_button = tk.Button(
            composer, text="➤ Enviar", command=self.send, bg=PANEL, fg=ACCENT,
            activebackground=TRACK, activeforeground=TEXT,
            disabledforeground=DISABLED, relief="flat", padx=10, pady=5,
        )
        self.send_button.grid(row=0, column=2)
        self.entry.bind("<Return>", self.send)
        self.attachment_row = tk.Frame(composer, bg=BACKGROUND)
        self.attachment_label = tk.Label(self.attachment_row, bg=BACKGROUND, fg=SECONDARY, anchor="w")
        self.attachment_label.pack(side=tk.LEFT, fill=tk.X, expand=True)
        tk.Button(
            self.attachment_row, text="Remover", command=self.clear_image, bg=PANEL,
            fg=TEXT, activebackground=TRACK, activeforeground=TEXT, relief="flat",
        ).pack(side=tk.RIGHT)
        self.entry.focus_set()
        root.protocol("WM_DELETE_WINDOW", self.close)

    def add_message(self, name, text, tag):
        self.history.configure(state="normal")
        self.history.insert(tk.END, f"› {name}\n", tag)
        if tag == "assistente":
            parts = re.split(r"\*\*([^*\n]+)\*\*", text.strip())
            for index, part in enumerate(parts):
                self.history.insert(tk.END, part, "negrito" if index % 2 else ())
        else:
            self.history.insert(tk.END, text.strip())
        self.history.insert(tk.END, "\n\n")
        self.history.configure(state="disabled")
        self.history.see(tk.END)

    def send(self, _event=None):
        text = self.entry.get().strip()
        image = self.attachment
        if self.reply_job is not None or not (text or image):
            return
        shown = f"{text}\n[Imagem: {image.name}]".strip() if image else text
        self.add_message("Você", shown, "usuario")
        self.entry.delete(0, tk.END)
        self.clear_image()
        self.start_reply(self.engine.reply, text, image)

    def start_reply(self, operation, *args):
        self.send_button.configure(state="disabled", text="Consultando…")
        self.reply_job = self.worker.submit(operation, *args)
        self.root.after(100, self.poll_reply)

    def check_morning(self):
        now = datetime.now(BRAZIL)
        if (now.hour, now.minute) == (8, 15):
            self.morning_due = now
        due = bool(self.morning_due and self.morning_due.date() == now.date())
        after_start = (now.hour, now.minute) >= (8, 15)
        minute = now.replace(second=0, microsecond=0)
        if (after_start and self.last_morning_check != minute and self.reply_job is None
                and not self.entry.get().strip() and not self.attachment):
            self.last_morning_check = minute
            try:
                legacy_done = False
                if self.test_vault is None:
                    ledger = self.state.path.with_name("UltimaRotina.txt")
                    if ledger.is_file():
                        with ledger.open("rb") as stream:
                            legacy_done = stream.read(10) == now.date().isoformat().encode("ascii")
                attempt = self.state.claim_morning(now, due=due, legacy_done=legacy_done)
                if attempt:
                    self.morning_due = None
                    self.start_reply(self.engine.run_scheduled_morning, now, attempt)
            except (OSError, sqlite3.Error) as error:
                self.engine.report("iniciar_rotina", error)
        self.root.after(5000, self.check_morning)

    def poll_reply(self):
        if not self.reply_job.done():
            self.root.after(100, self.poll_reply)
            return
        try:
            answer = self.reply_job.result()
        except (OSError, ValueError, RuntimeError) as error:
            self.engine.report("responder", error)
            answer = "Não consegui concluir a consulta, chefe. Confira a disponibilidade do Codex e do cofre."
        except Exception as error:
            self.engine.report("responder", error)
            answer = "A consulta foi interrompida, chefe."
        self.reply_job = None
        if answer:
            self.add_message(APP_NAME, answer, "assistente")
        self.send_button.configure(state="normal", text="➤ Enviar")
        self.entry.focus_set()
        self.refresh_usage()

    def refresh_usage(self):
        if self.usage_job is None:
            self.usage_job = self.worker.submit(get_display_usage)
            self.root.after(100, self.poll_usage)

    def poll_usage(self):
        if not self.usage_job.done():
            self.root.after(100, self.poll_usage)
            return
        try:
            self.usage = self.usage_job.result()
        except (OSError, ValueError):
            self.usage = Usage(partial=True)
        self.usage_job = None
        now = datetime.now(BRAZIL)
        for indicator, key in zip(self.quotas, ("primary", "secondary")):
            remaining = quota_remaining(self.usage.limits.get(key), now) if self.usage.live else None
            indicator.show_remaining(remaining)
        if self.usage_details_requested:
            self.usage_details_requested = False
            self.show_usage_details()

    def refresh_periodically(self):
        self.refresh_usage()
        self.root.after(60_000, self.refresh_periodically)

    def show_usage(self, _event=None):
        self.usage_details_requested = True
        self.refresh_usage()

    def show_usage_details(self):
        now = datetime.now(BRAZIL)
        lines = []
        for name, key in zip(("5 horas", "Semanal"), ("primary", "secondary")):
            window = self.usage.limits.get(key) or {}
            value = quota_remaining(window, now)
            if value is None:
                label = "sem leitura atual"
            else:
                qualifier = "disponível" if self.usage.live else "no último registro"
                label = f"{value:g}% {qualifier}"
            if window.get("resets_at"):
                reset = datetime.fromtimestamp(window["resets_at"], BRAZIL)
                label += f" · renovação {reset:%d/%m %H:%M}"
            lines.append(f"{name}: {label}")
        if self.usage.observed:
            source = "Leitura da conta" if self.usage.live else "Último registro local"
            lines.append(f"{source}: {self.usage.observed:%d/%m %H:%M}")
        if not self.usage.live:
            lines.append("A consulta atual da cota está indisponível.")
        messagebox.showinfo(f"Uso da {APP_NAME}", "\n".join(lines) + "\n\n" + usage_message(self.usage), parent=self.root)

    def close(self):
        if self.reply_job is not None:
            messagebox.showinfo(APP_NAME, "Aguarde a resposta para fechar a conversa.", parent=self.root)
            return
        self.worker.shutdown(wait=False, cancel_futures=True)
        self.root.destroy()

    def choose_image(self):
        image = filedialog.askopenfilename(
            parent=self.root, title="Anexar imagem",
            filetypes=[("Imagens", "*.png *.jpg *.jpeg *.webp *.gif *.bmp")],
        )
        if image:
            self.set_image(Path(image))

    def set_image(self, image):
        self.attachment = image
        self.attachment_label.configure(text=image.name)
        self.attachment_row.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(6, 0))

    def clear_image(self):
        self.attachment = None
        self.attachment_row.grid_remove()

    def verify(self):
        for size in ("760x560", "490x340", "1024x700"):
            self.root.geometry(size)
            self.root.update()
            assert self.quotas[0].winfo_x() > self.header.winfo_width() / 2
            assert self.quotas[1].winfo_x() + self.quotas[1].winfo_width() <= self.header.winfo_width()
            assert self.history.winfo_height() > 40
        for value, expected in [(0, "0%"), (56, "56%"), (100, "100%"), (None, "—")]:
            for indicator in self.quotas:
                indicator.show_remaining(value)
                assert indicator.percent.cget("text") == expected
                assert indicator.ring_image.width() == indicator.ring_size
        self.set_image(PORTRAIT)
        self.root.update()
        assert self.attachment_label.cget("text") == PORTRAIT.name and self.attachment_row.winfo_ismapped()
        self.clear_image()
        self.root.update()
        assert self.attachment is None and not self.attachment_row.winfo_ismapped()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verificar-janela", action="store_true")
    parser.add_argument("--cofre-de-teste", type=Path)
    parser.add_argument("--executar-rotina", action="store_true")
    args = parser.parse_args()
    test_vault = None
    if args.cofre_de_teste:
        test_vault = args.cofre_de_teste.resolve(strict=True)
        real_vault = VAULT.resolve()
        if test_vault.is_relative_to(real_vault) or real_vault.is_relative_to(test_vault):
            parser.error("Selecione uma cópia independente do cofre de trabalho.")
        if not (test_vault / "Secretaria em Bases" / "Virada.json").is_file():
            parser.error("A cópia de teste precisa conter as Bases operacionais.")

    if sys.platform == "win32":
        ctypes.windll.user32.SetProcessDPIAware()
        app_id = "Miguel.Secretaria.FRIDAY.Teste" if test_vault else "Miguel.Secretaria.FRIDAY"
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
    root = tk.Tk()
    preview = AnaWindow(root, test_vault)
    try:
        if args.verificar_janela:
            preview.verify()
            if sys.stdout is not None:
                print(f"Janela verificada com Tk {root.tk.call('info', 'patchlevel')}.")
        else:
            preview.refresh_periodically()
            root.after(0, preview.check_morning)
            if args.executar_rotina:
                root.after(0, lambda: preview.start_reply(preview.engine.reply, "Executar rotina das 8h15"))
            root.mainloop()
    finally:
        if args.verificar_janela:
            preview.close()


if __name__ == "__main__":
    main()

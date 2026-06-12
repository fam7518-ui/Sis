import datetime
import time
import os
import tkinter as tk
import customtkinter as ctk
from tkinter import filedialog, messagebox
from PIL import Image, ImageTk, ImageOps, ImageDraw, ImageFont
from google.cloud import vision
import io
import cv2
import numpy as np
import threading
import difflib
import csv
import json  # ✨ 1. ต้องเพิ่ม import json เข้าไปตรงนี้ครับ
from google import genai  # 2. ตรวจสอบว่าบรรทัดนี้มีอยู่แล้ว
import re
import sys
import queue

APP_DIR = os.path.dirname(os.path.abspath(__file__))
ORIGINAL_PROJECT_DIR = r"D:\Internship\SIS"

for extra_path in (APP_DIR, ORIGINAL_PROJECT_DIR):
    if os.path.isdir(extra_path) and extra_path not in sys.path:
        sys.path.insert(0, extra_path)

try:
    os.chdir(APP_DIR)
except Exception:
    pass

from smartcard.System import readers

THAI_NUM_FIX = {
    "O": "0",
    "o": "0",
    "Q": "0",
    "D": "0",
    "I": "1",
    "l": "1",
    "|": "1",
    "Z": "2",
    "S": "5",
    "G": "6",
    "T": "7",
    "B": "8",
    "g": "9",
}

THAI_TO_ARABIC = {
    "๐": "0",
    "๑": "1",
    "๒": "2",
    "๓": "3",
    "๔": "4",
    "๕": "5",
    "๖": "6",
    "๗": "7",
    "๘": "8",
    "๙": "9",
}


def fix_ocr_number(text):

    if not text:
        return ""

    text = str(text)

    result = ""

    for ch in text:
        ch = THAI_TO_ARABIC.get(ch, ch)
        ch = THAI_NUM_FIX.get(ch, ch)
        result += ch

    return result


# บังคับ UTF-8
if sys.stdout.encoding != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8")

# 🔒 โหลด Gemini API Key จากไฟล์ลับ
try:
    with open("gemini_key.json", "r", encoding="utf-8") as f:
        api_data = json.load(f)
        GENAI_API_KEY = api_data["gemini_api_key"]
except FileNotFoundError:
    from tkinter import messagebox
    messagebox.showerror("System Error", "ไม่พบไฟล์ gemini_key.json\nกรุณาตรวจสอบไฟล์ API Key")
    sys.exit()

gemini_client = genai.Client(api_key=GENAI_API_KEY)


# 🚀 ดึง Theme ที่แยกไว้มาใช้งาน
from theme import COLORS, FONTS, ENTRY_STYLE

# ⚠️ สำคัญมาก: ต้องมีไฟล์ vision_key.json อยู่ในโฟลเดอร์เดียวกับไฟล์โค้ดนี้
vision_key_candidates = [
    os.path.join(APP_DIR, "vision_key.json"),
    os.path.join(ORIGINAL_PROJECT_DIR, "vision_key.json"),
]
for key_path in vision_key_candidates:
    if os.path.exists(key_path):
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = key_path
        break
else:
    os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = os.path.join(
        APP_DIR, "vision_key.json"
    )


class CameraWorker(threading.Thread):
    def __init__(self, camera_url, frame_queue):
        super().__init__(daemon=True)
        self.camera_url = camera_url
        self.frame_queue = frame_queue
        self.running = True
        self.connection_error = False

    def run(self):
        # ✨ ตั้ง Timeout ให้สั้นลง (3 วินาที) ถ้าต่อไม่ติดให้รีบพังเลย จะได้ไม่ค้าง!
        os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "timeout;3000000"

        # ใส่ cv2.CAP_FFMPEG เข้าไปเพื่อให้มันจัดการ Error ของ Network ได้ดีขึ้น
        cap = cv2.VideoCapture(self.camera_url, cv2.CAP_FFMPEG)

        if not cap.isOpened():
            self.connection_error = True
            self.running = False
            return

        failed_reads = 0
        while self.running:
            ret, frame = cap.read()
            if ret:
                failed_reads = 0  # รีเซ็ตตัวนับถ้าอ่านภาพได้
                if self.frame_queue.full():
                    try:
                        self.frame_queue.get_nowait()
                    except:
                        pass
                self.frame_queue.put(frame)
            else:
                failed_reads += 1
                # ✨ ถ้าเชื่อมต่อได้ แต่ดึงภาพไม่ได้ติดกันเกิน 50 ครั้ง (ประมาณ 2 วินาที) ให้ถือว่าพัง!
                if failed_reads > 50:
                    self.connection_error = True
                    self.running = False
                    break
                time.sleep(0.05)

        cap.release()


class SIS_App:
    def __init__(self, root):
        self.root = root
        self.root.title("Smart Identity Scanner (SIS) - Assiddiq Islamic Cooperative")

        # 🚀 1. ตั้งค่าหน้าต่างโปรแกรม
        self.root.minsize(900, 800)
        screen_width = self.root.winfo_screenwidth()
        screen_height = self.root.winfo_screenheight()
        self.root.geometry(f"{screen_width}x{screen_height}+0+0")

        try:
            self.root.after(0, lambda: self.root.state("zoomed"))
        except:
            pass

        self.root.configure(fg_color=COLORS["bg_main"])

        try:
            self.client = vision.ImageAnnotatorClient()
        except Exception as e:
            messagebox.showerror(
                "System Error",
                f"ไม่สามารถเชื่อมต่อเซิร์ฟเวอร์ได้:\n{str(e)}\n\nโปรดตรวจสอบไฟล์ vision_key.json",
            )

        self.setup_ui()
        self.frame_queue = queue.Queue(maxsize=10)

        self.cap = None
        self.is_streaming = False
        self.current_frame = None

        self.stable_counter = 0

        # ✨ เพิ่มบรรทัดนี้: โหลดโมเดลสแกนหน้าเตรียมรอไว้เลยตั้งแต่เปิดโปรแกรม จะได้ไม่ช้า!
        self.face_cascade = cv2.CascadeClassifier(
            cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        )

        self.root.bind(
            "<space>", lambda event: self.take_snapshot() if self.is_streaming else None
        )

        self.root.bind(
            "<space>", lambda event: self.take_snapshot() if self.is_streaming else None
        )

    def setup_ui(self):
        # --- 🟢 Header ---
        self.header_frame = ctk.CTkFrame(
            self.root, fg_color=COLORS["bg_header"], corner_radius=0, height=70
        )
        self.header_frame.pack(fill="x")

        ctk.CTkLabel(
            self.header_frame,
            text="ระบบจัดการข้อมูลบัตรประจำตัวประชาชน (Smart Identity Scanner)",
            font=ctk.CTkFont(family="Tahoma", size=20, weight="bold"),
            text_color=COLORS["text_light"],
        ).pack(pady=15)

        # --- ⚪ Mode Selection ---
        self.scan_mode = ctk.StringVar(value="id_card")
        mode_frame = ctk.CTkFrame(self.root, fg_color="transparent")
        mode_frame.pack(pady=15)

        ctk.CTkLabel(
            mode_frame,
            text="เลือกประเภทเอกสาร:",
            font=ctk.CTkFont(family="Tahoma", size=14, weight="bold"),
        ).pack(side="left", padx=10)

        modes = [
            ("สแกนบัตรประชาชน", "id_card"),
            ("สแกนโฉนดที่ดิน", "title_deed"),
        ]

        for text, val in modes:
            ctk.CTkRadioButton(
                mode_frame,
                text=text,
                variable=self.scan_mode,
                value=val,
                font=ctk.CTkFont(family="Tahoma", size=14),
                command=self.change_ui_mode,
                hover_color=COLORS["btn_primary"],
            ).pack(side="left", padx=10)

        # --- 🛠 Toolbar ---
        toolbar = ctk.CTkFrame(
            self.root, fg_color=COLORS["frame_bg"], corner_radius=20, border_width=1
        )
        toolbar.pack(fill="x", padx=20, pady=5)

        self.btn_upload = ctk.CTkButton(
            toolbar,
            text="📁 เลือกรูปภาพ (Browse)",
            command=self.upload_file,
            fg_color="#e6f5f1",
            text_color="#247c66",
            hover_color="#cbebe1",
            font=ctk.CTkFont(family="Tahoma", size=12, weight="bold"),
        )
        self.btn_upload.pack(side="left", padx=15, pady=15)

        self.btn_camera = ctk.CTkButton(
            toolbar,
            text="📷 เปิดกล้อง",
            command=self.open_camera,
            fg_color="#0ea5e9",
            text_color="white",
            hover_color="#0369a1",
            font=ctk.CTkFont(family="Tahoma", size=12, weight="bold"),
        )

        self.btn_camera.pack(side="left", padx=10)

        self.btn_smartcard = ctk.CTkButton(
            toolbar,
            text="💳 อ่านจากชิปบัตร",
            command=self.read_smartcard,
            fg_color="#7c3aed",
            text_color="white",
            hover_color="#6d28d9",
            font=ctk.CTkFont(family="Tahoma", size=12, weight="bold"),
        )

        self.btn_smartcard.pack(side="left", padx=10)

        self.btn_snapshot = ctk.CTkButton(
            toolbar,
            text="📸 ถ่ายภาพ (Snapshot)",
            command=self.take_snapshot,
            state="normal",
            fg_color="#f2b3b6",
            text_color="#593234",
            hover_color="#db9c9f",
            font=ctk.CTkFont(family="Tahoma", size=12, weight="bold"),
        )

        # 🟢 เพิ่มบรรทัดนี้ครับ:
        self.btn_snapshot.pack(side="left", padx=10)

        self.btn_ocr = ctk.CTkButton(
            toolbar,
            text="🚀 ประมวลผลข้อมูล (Run OCR)",
            command=self.do_ocr,
            fg_color="#319980",
            text_color="white",
            hover_color="#247c66",
            font=ctk.CTkFont(family="Tahoma", size=14, weight="bold"),
            width=180,
        )
        self.btn_ocr.pack(side="right", padx=15)

        # --- Main Layout ---
        main_frame = ctk.CTkFrame(self.root, fg_color="transparent")
        main_frame.pack(fill="both", expand=True, padx=20, pady=10)

        # 1. Left Frame (Image)
        left_frame = ctk.CTkFrame(
            main_frame, fg_color=COLORS["frame_bg"], corner_radius=20, border_width=1
        )
        left_frame.pack(side="left", fill="both", expand=True, padx=(0, 10))

        ctk.CTkLabel(
            left_frame,
            text="ภาพถ่ายเอกสาร",
            font=ctk.CTkFont(family="Tahoma", size=14, weight="bold"),
        ).pack(pady=(15, 5))

        self.lbl_original = ctk.CTkLabel(
            left_frame,
            text="[ กรุณาอัปโหลดรูปภาพ หรือ เปิดกล้อง ]",
            fg_color="#f1f5f9",
            corner_radius=20,
            text_color=COLORS["text_muted"],
            font=ctk.CTkFont(family="Tahoma", size=12),
        )
        self.lbl_original.pack(pady=10, padx=20, fill="both", expand=True)

        ctk.CTkLabel(
            left_frame,
            text="* รองรับไฟล์รูปภาพสีต้นฉบับ ไม่จำเป็นต้องปรับแต่งภาพก่อนอัปโหลด",
            font=ctk.CTkFont(family="Tahoma", size=10),
            text_color=COLORS["text_muted"],
        ).pack(pady=10)

        # 2. Right Frame (Result Data)
        self.right_frame = ctk.CTkFrame(
            main_frame, fg_color=COLORS["frame_bg"], corner_radius=20, border_width=1
        )
        self.right_frame.pack(side="right", fill="both", expand=True, padx=(10, 0))

        self.lbl_right_title = ctk.CTkLabel(
            self.right_frame,
            text="ข้อมูลจำเพาะส่วนบุคคล (Personal Information)",
            font=ctk.CTkFont(family="Tahoma", size=14, weight="bold"),
        )
        self.lbl_right_title.pack(pady=(15, 10))

        self.setup_info_fields()

    def setup_info_fields(self):
        action_frame = ctk.CTkFrame(self.right_frame, fg_color="transparent")
        action_frame.pack(side="bottom", fill="x", padx=20, pady=(10, 20))

        self.btn_clear = ctk.CTkButton(
            action_frame,
            text="🗑️ ล้างข้อมูล",
            command=self.clear_data,
            fg_color="#ec6060",
            text_color="#F8F9F4",
            hover_color="#ee3d4b",
            font=ctk.CTkFont(family="Tahoma", size=12, weight="bold"),
            width=120,
        )
        self.btn_clear.pack(side="left", padx=(0, 10))

        self.btn_save = ctk.CTkButton(
            action_frame,
            text="💾 บันทึกข้อมูล",
            command=self.save_data,
            fg_color="#319980",
            text_color="white",
            hover_color="#247c66",
            font=ctk.CTkFont(family="Tahoma", size=14, weight="bold"),
        )
        self.btn_save.pack(side="left", expand=True, fill="x")

        form_frame = ctk.CTkScrollableFrame(self.right_frame, fg_color="transparent")
        self.form_frame = form_frame
        form_frame.pack(side="top", fill="both", expand=True, padx=20, pady=(10, 0))

        label_title_color, label_text_color = "#065f46", "#1f2937"
        entry_fg_color, entry_border_color = "#f9fafb", "#d1d5db"
        label_title_font = ctk.CTkFont(family="Tahoma", size=12, weight="bold")
        label_normal_font = ctk.CTkFont(family="Tahoma", size=12)
        pad_y, entry_h = (0, 5), 30
        form_frame.grid_columnconfigure((0, 1, 2), weight=1)

        # ID
        self.lbl_id_title = ctk.CTkLabel(
            form_frame,
            text="เลขประจำตัวประชาชน:",
            font=label_title_font,
            text_color=label_title_color,
        )
        self.lbl_id_title.grid(row=0, column=0, sticky="w")
        self.ent_id = ctk.CTkEntry(
            form_frame,
            font=ctk.CTkFont(family="Tahoma", size=14, weight="bold"),
            height=32,
            fg_color=entry_fg_color,
            border_color=entry_border_color,
            # ✨ เพิ่มบรรทัดนี้ เพื่อเปลี่ยนเป็นโหมดอ่านอย่างเดียว
            state="readonly",
        )
        self.ent_id.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(0, 10))

        # ==========================================
        # ✨ ทริคพิเศษ: ระบบปลดล็อคตัวเองอัตโนมัติ (Monkey Patching)
        # ==========================================
        _orig_insert = self.ent_id.insert
        _orig_delete = self.ent_id.delete

        def safe_insert(index, text):
            self.ent_id.configure(state="normal")  # ปลดล็อคชั่วคราว
            _orig_insert(index, text)  # หยอดข้อมูล
            self.ent_id.configure(state="readonly")  # ล็อคกลับทันที

        def safe_delete(first, last=None):
            self.ent_id.configure(state="normal")  # ปลดล็อคชั่วคราว
            if last is None:
                _orig_delete(first)
            else:
                _orig_delete(first, last)  # ลบข้อมูล
            self.ent_id.configure(state="readonly")  # ล็อคกลับทันที

        # นำคำสั่งใหม่ที่ฉลาดขึ้น ไปทำงานทับคำสั่งเดิมของตัวแปรนี้
        self.ent_id.insert = safe_insert
        self.ent_id.delete = safe_delete
        # ==========================================

        # Thai Name
        self.lbl_prefix_th_title = ctk.CTkLabel(
            form_frame,
            text="คำนำหน้า:",
            font=label_normal_font,
            text_color=label_text_color,
        )
        self.lbl_prefix_th_title.grid(row=2, column=0, sticky="w")
        self.lbl_name_th_title = ctk.CTkLabel(
            form_frame,
            text="ชื่อ (TH):",
            font=label_normal_font,
            text_color=label_text_color,
        )
        self.lbl_name_th_title.grid(row=2, column=1, sticky="w", padx=5)
        self.lbl_lastname_th_title = ctk.CTkLabel(
            form_frame,
            text="นามสกุล (TH):",
            font=label_normal_font,
            text_color=label_text_color,
        )
        self.lbl_lastname_th_title.grid(row=2, column=2, sticky="w", padx=5)

        self.ent_prefix_th = ctk.CTkEntry(
            form_frame,
            font=label_normal_font,
            height=entry_h,
            fg_color=entry_fg_color,
            border_color=entry_border_color,
        )
        self.ent_prefix_th.grid(row=3, column=0, sticky="ew", pady=pad_y)
        self.ent_name_th = ctk.CTkEntry(
            form_frame,
            font=label_normal_font,
            height=entry_h,
            fg_color=entry_fg_color,
            border_color=entry_border_color,
        )
        self.ent_name_th.grid(row=3, column=1, sticky="ew", padx=5, pady=pad_y)
        self.ent_lastname_th = ctk.CTkEntry(
            form_frame,
            font=label_normal_font,
            height=entry_h,
            fg_color=entry_fg_color,
            border_color=entry_border_color,
        )
        self.ent_lastname_th.grid(row=3, column=2, sticky="ew", padx=5, pady=pad_y)

        # English Name
        self.lbl_prefix_en_title = ctk.CTkLabel(
            form_frame,
            text="Prefix:",
            font=label_normal_font,
            text_color=label_text_color,
        )
        self.lbl_prefix_en_title.grid(row=4, column=0, sticky="w")
        self.lbl_name_en_title = ctk.CTkLabel(
            form_frame,
            text="ชื่อ (EN):",
            font=label_normal_font,
            text_color=label_text_color,
        )
        self.lbl_name_en_title.grid(row=4, column=1, sticky="w", padx=5)
        self.lbl_lastname_en_title = ctk.CTkLabel(
            form_frame,
            text="นามสกุล (EN):",
            font=label_normal_font,
            text_color=label_text_color,
        )
        self.lbl_lastname_en_title.grid(row=4, column=2, sticky="w", padx=5)

        self.ent_prefix_en = ctk.CTkEntry(
            form_frame,
            font=label_normal_font,
            height=entry_h,
            fg_color=entry_fg_color,
            border_color=entry_border_color,
        )
        self.ent_prefix_en.grid(row=5, column=0, sticky="ew", pady=pad_y)
        self.ent_name_en = ctk.CTkEntry(
            form_frame,
            font=label_normal_font,
            height=entry_h,
            fg_color=entry_fg_color,
            border_color=entry_border_color,
        )
        self.ent_name_en.grid(row=5, column=1, sticky="ew", padx=5, pady=pad_y)
        self.ent_lastname_en = ctk.CTkEntry(
            form_frame,
            font=label_normal_font,
            height=entry_h,
            fg_color=entry_fg_color,
            border_color=entry_border_color,
        )
        self.ent_lastname_en.grid(row=5, column=2, sticky="ew", padx=5, pady=pad_y)

        # DOB & Religion
        self.lbl_dob_title = ctk.CTkLabel(
            form_frame,
            text="วันเกิด (DOB):",
            font=label_title_font,
            text_color=label_title_color,
        )
        self.lbl_dob_title.grid(row=6, column=0, sticky="w")
        self.lbl_religion_title = ctk.CTkLabel(
            form_frame,
            text="ศาสนา (Religion):",
            font=label_title_font,
            text_color=label_title_color,
        )
        self.lbl_religion_title.grid(row=6, column=1, sticky="w", padx=5)

        self.ent_dob = ctk.CTkEntry(
            form_frame,
            font=label_normal_font,
            height=entry_h,
            fg_color=entry_fg_color,
            border_color=entry_border_color,
        )
        self.ent_dob.grid(row=7, column=0, sticky="ew", pady=pad_y)
        self.ent_religion = ctk.CTkEntry(
            form_frame,
            font=label_normal_font,
            height=entry_h,
            fg_color=entry_fg_color,
            border_color=entry_border_color,
        )
        self.ent_religion.grid(
            row=7, column=1, columnspan=2, sticky="ew", padx=5, pady=pad_y
        )

        # Issue & Expiry
        self.lbl_issue_title = ctk.CTkLabel(
            form_frame,
            text="วันที่ออกบัตร:",
            font=label_title_font,
            text_color=label_title_color,
        )
        self.lbl_issue_title.grid(row=8, column=0, sticky="w")
        self.lbl_expiry_title = ctk.CTkLabel(
            form_frame,
            text="วันบัตรหมดอายุ:",
            font=label_title_font,
            text_color=label_title_color,
        )
        self.lbl_expiry_title.grid(row=8, column=1, sticky="w", padx=5)

        self.ent_issue = ctk.CTkEntry(
            form_frame,
            font=label_normal_font,
            height=entry_h,
            fg_color=entry_fg_color,
            border_color=entry_border_color,
        )
        self.ent_issue.grid(row=9, column=0, sticky="ew", pady=pad_y)
        self.ent_expiry = ctk.CTkEntry(
            form_frame,
            font=label_normal_font,
            height=entry_h,
            fg_color=entry_fg_color,
            border_color=entry_border_color,
        )
        self.ent_expiry.grid(
            row=9, column=1, columnspan=2, sticky="ew", padx=5, pady=pad_y
        )

        # Address (ส่วนที่อยู่หลัก บ้านเลขที่ หมู่ ซอย)
        self.lbl_address_title = ctk.CTkLabel(
            form_frame,
            text="บ้านเลขที่/หมู่/ซอย:",
            font=label_title_font,
            text_color=label_title_color,
        )
        self.lbl_address_title.grid(row=12, column=0, sticky="w", pady=(5, 0))

        self.txt_address = ctk.CTkTextbox(
            form_frame,
            font=ctk.CTkFont(family="Tahoma", size=13),
            border_width=1,
            fg_color=entry_fg_color,
            border_color=entry_border_color,
            height=60,
        )
        self.txt_address.grid(row=13, column=0, columnspan=3, sticky="ew", pady=(2, 10))

        # ✨ ส่วนที่เพิ่มใหม่: ตำบล อำเภอ จังหวัด
        self.lbl_subdist = ctk.CTkLabel(
            form_frame,
            text="ตำบล/แขวง:",
            font=label_normal_font,
            text_color=label_text_color,
        )
        self.lbl_subdist.grid(row=14, column=0, sticky="w")
        self.lbl_district = ctk.CTkLabel(
            form_frame,
            text="อำเภอ/เขต:",
            font=label_normal_font,
            text_color=label_text_color,
        )
        self.lbl_district.grid(row=14, column=1, sticky="w", padx=5)
        self.lbl_province = ctk.CTkLabel(
            form_frame,
            text="จังหวัด:",
            font=label_normal_font,
            text_color=label_text_color,
        )
        self.lbl_province.grid(row=14, column=2, sticky="w", padx=5)

        self.ent_subdist = ctk.CTkEntry(
            form_frame,
            font=label_normal_font,
            height=entry_h,
            fg_color=entry_fg_color,
            border_color=entry_border_color,
        )
        self.ent_subdist.grid(row=15, column=0, sticky="ew", pady=pad_y)
        self.ent_district = ctk.CTkEntry(
            form_frame,
            font=label_normal_font,
            height=entry_h,
            fg_color=entry_fg_color,
            border_color=entry_border_color,
        )
        self.ent_district.grid(row=15, column=1, sticky="ew", padx=5, pady=pad_y)
        self.ent_province = ctk.CTkEntry(
            form_frame,
            font=label_normal_font,
            height=entry_h,
            fg_color=entry_fg_color,
            border_color=entry_border_color,
        )
        self.ent_province.grid(row=15, column=2, sticky="ew", padx=5, pady=pad_y)

        # 🌟 สร้างแถบ Header สำหรับแบ่ง Zone โฉนด
        zone_font = ctk.CTkFont(family="Tahoma", size=13, weight="bold")
        self.lbl_zone_doc = ctk.CTkLabel(
            form_frame,
            text="📄 ข้อมูลโฉนด (Document Info)",
            font=zone_font,
            text_color="white",
            fg_color="#115e59",
            corner_radius=5,
            padx=10,
            pady=4,
        )
        self.lbl_zone_loc = ctk.CTkLabel(
            form_frame,
            text="📍 ตำแหน่งที่ดิน (Location)",
            font=zone_font,
            text_color="white",
            fg_color="#115e59",
            corner_radius=5,
            padx=10,
            pady=4,
        )
        self.lbl_zone_detail = ctk.CTkLabel(
            form_frame,
            text="👤 ผู้ถือกรรมสิทธิ์ (Owner Details)",
            font=zone_font,
            text_color="white",
            fg_color="#115e59",
            corner_radius=5,
            padx=10,
            pady=4,
        )
        self.lbl_zone_issue = ctk.CTkLabel(
            form_frame,
            text="📝 การออกโฉนด (Issuance Info)",
            font=zone_font,
            text_color="white",
            fg_color="#115e59",
            corner_radius=5,
            padx=10,
            pady=4,
        )

        # 🌟 แถบ Header สำหรับข้อมูลด้านหลังโฉนด
        self.lbl_zone_back = ctk.CTkLabel(
            form_frame,
            text="🔄 สารบัญจดทะเบียน (ข้อมูลด้านหลังโฉนด)",
            font=zone_font,
            text_color="white",
            fg_color="#4f46e5",
            corner_radius=5,
            padx=10,
            pady=4,
        )

        # 🌟 เพิ่ม Dropdown ตัวเลือกประเภทโฉนดที่ดิน
        self.lbl_deed_type = ctk.CTkLabel(
            form_frame,
            text="ประเภทเอกสารสิทธิ์:",
            font=label_title_font,
            text_color=label_title_color,
        )

        # ✨ อัปเดต Requirement ใหม่จากพี่ที่สหกรณ์
        self.deed_types = [
            "น.ส.4 จ. (ครุฑแดง)",
            "น.ส.3 ก. (ครุฑเขียว)",
            "น.ส.3 (ครุฑดำ)",
        ]

        self.opt_deed_type = ctk.CTkOptionMenu(
            form_frame,
            values=self.deed_types,
            font=label_normal_font,
            height=entry_h,
            fg_color=entry_fg_color,
            text_color=label_text_color,
            button_color="#319980",
            button_hover_color="#247c66",
            command=self.on_deed_type_change,
        )

        # 🌟 ฟีเจอร์ใหม่: ตัวเลือกสแกน หน้า/หลัง (ปุ่ม Radio)
        self.deed_side = ctk.StringVar(value="front")  # ค่าเริ่มต้นคือด้านหน้า
        self.frame_deed_side = ctk.CTkFrame(form_frame, fg_color="transparent")

        self.rb_front = ctk.CTkRadioButton(
            self.frame_deed_side,
            text="📄 สแกนด้านหน้า (ข้อมูลโฉนด)",
            variable=self.deed_side,
            value="front",
            font=ctk.CTkFont(family="Tahoma", size=13, weight="bold"),
            hover_color=COLORS["btn_primary"],
        )
        self.rb_back = ctk.CTkRadioButton(
            self.frame_deed_side,
            text="🔄 สแกนด้านหลัง (สารบัญจดทะเบียน)",
            variable=self.deed_side,
            value="back",
            font=ctk.CTkFont(family="Tahoma", size=13, weight="bold"),
            hover_color=COLORS["btn_primary"],
        )
        self.rb_front.pack(side="left", padx=(0, 20))
        self.rb_back.pack(side="left")

        # 🌟 สร้างฟิลด์ข้อมูลโฉนดรวมทั้งหน้าและหลัง
        self.deed_fields = [
            "deed_no",
            "deed_vol",
            "deed_page",
            "deed_district",
            "deed_province",
            "loc_rawang",
            "loc_land_no",
            "loc_survey",
            "loc_subdist",
            "owner_name",
            "owner_nat",
            "owner_house",
            "owner_moo",
            "owner_road",
            "owner_soi",
            "owner_subdist",
            "owner_district",
            "owner_province",
            "issue_area",
            "issue_area_text",
            "issue_scale",
            "issue_date",
            "issue_officer",
            "back_date",
            "back_type",
            "back_grantor",
            "back_grantee",
            "back_area",
            "back_remain",
            "back_new_deed",
            "back_officer",
        ]

        for field in self.deed_fields:
            setattr(
                self,
                f"lbl_{field}",
                ctk.CTkLabel(
                    form_frame,
                    text="",
                    font=label_title_font,
                    text_color=label_title_color,
                ),
            )
            setattr(
                self,
                f"ent_{field}",
                ctk.CTkEntry(
                    form_frame,
                    font=label_normal_font,
                    height=entry_h,
                    fg_color=entry_fg_color,
                    border_color=entry_border_color,
                ),
            )

    def change_ui_mode(self):
        mode = self.scan_mode.get()

        if hasattr(self, "lbl_zone_doc"):
            self.lbl_zone_doc.grid_forget()
            self.lbl_zone_loc.grid_forget()
            self.lbl_zone_detail.grid_forget()
            self.lbl_zone_issue.grid_forget()
            self.lbl_zone_back.grid_forget()
            self.lbl_deed_type.grid_forget()
            self.opt_deed_type.grid_forget()
            if hasattr(self, "frame_deed_side"):
                self.frame_deed_side.grid_forget()

        if hasattr(self, "deed_fields"):
            for field in self.deed_fields:
                if hasattr(self, f"lbl_{field}"):
                    getattr(self, f"lbl_{field}").grid_forget()
                    getattr(self, f"ent_{field}").grid_forget()

        id_card_widgets = [
            self.lbl_id_title,
            self.ent_id,
            self.lbl_prefix_th_title,
            self.ent_prefix_th,
            self.lbl_name_th_title,
            self.ent_name_th,
            self.lbl_lastname_th_title,
            self.ent_lastname_th,
            self.lbl_prefix_en_title,
            self.ent_prefix_en,
            self.lbl_name_en_title,
            self.ent_name_en,
            self.lbl_lastname_en_title,
            self.ent_lastname_en,
            self.lbl_dob_title,
            self.ent_dob,
            self.lbl_religion_title,
            self.ent_religion,
            self.lbl_issue_title,
            self.ent_issue,
            self.lbl_expiry_title,
            self.ent_expiry,
            self.lbl_address_title,
            self.txt_address,
            self.lbl_subdist,
            self.ent_subdist,
            self.lbl_district,
            self.ent_district,
            self.lbl_province,
            self.ent_province,
        ]
        for w in id_card_widgets:
            w.grid_forget()

        if mode == "id_card":
            self.lbl_right_title.configure(
                text="ข้อมูลจำเพาะส่วนบุคคล (Personal Information)"
            )
            self.lbl_id_title.configure(text="เลขประจำตัวประชาชน:")
            self.lbl_id_title.grid(row=0, column=0, sticky="w")
            self.ent_id.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(0, 10))

            self.lbl_prefix_th_title.grid(row=2, column=0, sticky="w")
            self.lbl_name_th_title.grid(row=2, column=1, sticky="w", padx=5)
            self.lbl_lastname_th_title.grid(row=2, column=2, sticky="w", padx=5)
            self.ent_prefix_th.grid(row=3, column=0, sticky="ew", pady=(0, 5))
            self.ent_name_th.grid(row=3, column=1, sticky="ew", padx=5, pady=(0, 5))
            self.ent_lastname_th.grid(row=3, column=2, sticky="ew", padx=5, pady=(0, 5))

            self.lbl_prefix_en_title.grid(row=4, column=0, sticky="w")
            self.lbl_name_en_title.grid(row=4, column=1, sticky="w", padx=5)
            self.lbl_lastname_en_title.grid(row=4, column=2, sticky="w", padx=5)
            self.ent_prefix_en.grid(row=5, column=0, sticky="ew", pady=(0, 5))
            self.ent_name_en.grid(row=5, column=1, sticky="ew", padx=5, pady=(0, 5))
            self.ent_lastname_en.grid(row=5, column=2, sticky="ew", padx=5, pady=(0, 5))

            self.lbl_dob_title.grid(row=6, column=0, sticky="w")
            self.lbl_religion_title.grid(row=6, column=1, sticky="w", padx=5)
            self.ent_dob.grid(row=7, column=0, sticky="ew", pady=(0, 5))
            self.ent_religion.grid(
                row=7, column=1, columnspan=2, sticky="ew", padx=5, pady=(0, 5)
            )

            self.lbl_issue_title.grid(row=8, column=0, sticky="w")
            self.lbl_expiry_title.grid(row=8, column=1, sticky="w", padx=5)
            self.ent_issue.grid(row=9, column=0, sticky="ew", pady=(0, 5))
            self.ent_expiry.grid(
                row=9, column=1, columnspan=2, sticky="ew", padx=5, pady=(0, 5)
            )

            self.lbl_address_title.grid(row=12, column=0, sticky="w", pady=(5, 0))
            self.txt_address.grid(
                row=13, column=0, columnspan=3, sticky="ew", pady=(2, 10)
            )  # ✨ เพิ่มการจัดวาง (grid) ของ ตำบล อำเภอ จังหวัด เข้าไป
            self.lbl_subdist.grid(row=14, column=0, sticky="w")
            self.lbl_district.grid(row=14, column=1, sticky="w", padx=5)
            self.lbl_province.grid(row=14, column=2, sticky="w", padx=5)
            self.ent_subdist.grid(row=15, column=0, sticky="ew", pady=(0, 5))
            self.ent_district.grid(row=15, column=1, sticky="ew", padx=5, pady=(0, 5))
            self.ent_province.grid(row=15, column=2, sticky="ew", padx=5, pady=(0, 5))

        elif mode == "title_deed":
            self.lbl_right_title.configure(
                text="ข้อมูลโฉนดที่ดิน (Title Deed Information)"
            )
            self.lbl_deed_type.grid(row=0, column=0, sticky="w", padx=5)
            self.opt_deed_type.grid(
                row=1, column=0, columnspan=3, sticky="ew", padx=5, pady=(0, 10)
            )
            if hasattr(self, "frame_deed_side"):
                self.frame_deed_side.grid(
                    row=2, column=0, columnspan=3, sticky="w", padx=5, pady=(5, 15)
                )

            self.lbl_zone_doc.grid(
                row=3, column=0, columnspan=3, sticky="ew", pady=(5, 10)
            )
            labels_z1 = ["เลขที่:", "เล่ม:", "หน้า:", "อำเภอ:", "จังหวัด:"]
            fields_z1 = [
                self.ent_deed_no,
                self.ent_deed_vol,
                self.ent_deed_page,
                self.ent_deed_district,
                self.ent_deed_province,
            ]
            for i, (lbl_txt, ent) in enumerate(zip(labels_z1, fields_z1)):
                getattr(self, f"lbl_{self.deed_fields[i]}").configure(text=lbl_txt)
                getattr(self, f"lbl_{self.deed_fields[i]}").grid(
                    row=4 + (i // 3) * 2, column=i % 3, sticky="w", padx=5
                )
                ent.grid(
                    row=5 + (i // 3) * 2,
                    column=i % 3,
                    sticky="ew",
                    padx=5,
                    pady=(0, 10),
                )

            self.lbl_zone_loc.grid(
                row=8, column=0, columnspan=3, sticky="ew", pady=(5, 10)
            )
            labels_z2 = ["ระวาง:", "เลขที่ดิน:", "หน้าสำรวจ:", "ตำบล:"]
            fields_z2 = [
                self.ent_loc_rawang,
                self.ent_loc_land_no,
                self.ent_loc_survey,
                self.ent_loc_subdist,
            ]
            for i, (lbl_txt, ent) in enumerate(zip(labels_z2, fields_z2)):
                idx = i + 5
                getattr(self, f"lbl_{self.deed_fields[idx]}").configure(text=lbl_txt)
                getattr(self, f"lbl_{self.deed_fields[idx]}").grid(
                    row=9 + (i // 3) * 2, column=i % 3, sticky="w", padx=5
                )
                ent.grid(
                    row=10 + (i // 3) * 2,
                    column=i % 3,
                    sticky="ew",
                    padx=5,
                    pady=(0, 10),
                )

            self.lbl_zone_detail.grid(
                row=13, column=0, columnspan=3, sticky="ew", pady=(5, 10)
            )
            labels_z3 = [
                "ให้แก่:",
                "สัญชาติ:",
                "อยู่บ้านเลขที่:",
                "หมู่ที่:",
                "ถนน:",
                "ซอย:",
                "ตำบล:",
                "อำเภอ:",
                "จังหวัด:",
            ]
            fields_z3 = [
                self.ent_owner_name,
                self.ent_owner_nat,
                self.ent_owner_house,
                self.ent_owner_moo,
                self.ent_owner_road,
                self.ent_owner_soi,
                self.ent_owner_subdist,
                self.ent_owner_district,
                self.ent_owner_province,
            ]
            for i, (lbl_txt, ent) in enumerate(zip(labels_z3, fields_z3)):
                idx = i + 9
                getattr(self, f"lbl_{self.deed_fields[idx]}").configure(text=lbl_txt)
                getattr(self, f"lbl_{self.deed_fields[idx]}").grid(
                    row=14 + (i // 3) * 2, column=i % 3, sticky="w", padx=5
                )
                ent.grid(
                    row=15 + (i // 3) * 2,
                    column=i % 3,
                    sticky="ew",
                    padx=5,
                    pady=(0, 10),
                )

            self.lbl_zone_issue.grid(
                row=20, column=0, columnspan=3, sticky="ew", pady=(5, 10)
            )
            labels_z4 = [
                "เนื้อที่ (ตัวเลข):",
                "เนื้อที่ (ตัวหนังสือ):",
                "มาตราส่วน:",
                "วันที่ออก:",
                "เจ้าพนักงานที่ดิน:",
            ]
            fields_z4 = [
                self.ent_issue_area,
                self.ent_issue_area_text,
                self.ent_issue_scale,
                self.ent_issue_date,
                self.ent_issue_officer,
            ]
            for i, (lbl_txt, ent) in enumerate(zip(labels_z4, fields_z4)):
                idx = i + 18
                getattr(self, f"lbl_{self.deed_fields[idx]}").configure(text=lbl_txt)
                getattr(self, f"lbl_{self.deed_fields[idx]}").grid(
                    row=21 + (i // 3) * 2, column=i % 3, sticky="w", padx=5
                )
                ent.grid(
                    row=22 + (i // 3) * 2,
                    column=i % 3,
                    sticky="ew",
                    padx=5,
                    pady=(0, 10),
                )

            self.lbl_zone_back.grid(
                row=25, column=0, columnspan=3, sticky="ew", pady=(15, 10)
            )
            labels_z5 = [
                "จดทะเบียน วัน/เดือน/ปี:",
                "ประเภทการจดทะเบียน:",
                "ผู้ให้สัญญา:",
                "ผู้รับสัญญา:",
                "เนื้อที่ดินตามสัญญา:",
                "เนื้อที่ดินคงเหลือ:",
                "ระวาง/โฉนดที่ดินใหม่:",
                "เจ้าพนักงานที่ดิน:",
            ]
            fields_z5 = [
                self.ent_back_date,
                self.ent_back_type,
                self.ent_back_grantor,
                self.ent_back_grantee,
                self.ent_back_area,
                self.ent_back_remain,
                self.ent_back_new_deed,
                self.ent_back_officer,
            ]
            start_row = 26
            for i, (lbl_txt, ent) in enumerate(zip(labels_z5, fields_z5)):
                idx = i + 23
                getattr(self, f"lbl_{self.deed_fields[idx]}").configure(text=lbl_txt)
                is_right = i % 2 != 0
                row_idx = start_row + (i // 2) * 2
                col_idx = 1 if is_right else 0
                getattr(self, f"lbl_{self.deed_fields[idx]}").grid(
                    row=row_idx, column=col_idx, sticky="w", padx=5
                )
                ent.grid(
                    row=row_idx + 1,
                    column=col_idx,
                    columnspan=2 if is_right else 1,
                    sticky="ew",
                    padx=5,
                    pady=(0, 10),
                )

            if hasattr(self, "on_deed_type_change") and hasattr(self, "opt_deed_type"):
                self.on_deed_type_change(self.opt_deed_type.get())

        self.root.update_idletasks()

        # ✨ เพิ่มโค้ด 2 บรรทัดนี้ สั่งให้ Scrollbar เลื่อนกลับไปที่แกน Y ตำแหน่ง 0 (บนสุด) เสมอ
        if hasattr(self, "form_frame"):
            self.form_frame._parent_canvas.yview_moveto(0)

    def display_image_from_array(self, img_array):
        # เปลี่ยนจาก BGR เป็น RGB
        img_rgb = cv2.cvtColor(img_array, cv2.COLOR_BGR2RGB)
        img_obj = Image.fromarray(img_rgb)

        # ✨ ขยายขนาดพรีวิวให้ใหญ่สะใจ (จากเดิม 400x280)
        img_obj.thumbnail((450, 320))

        # สร้าง CTkImage
        self.current_img_tk = ctk.CTkImage(
            light_image=img_obj,
            dark_image=img_obj,
            size=(img_obj.width, img_obj.height),
        )

        # อัปเดต Label
        self.lbl_original.configure(image=self.current_img_tk, text="")
        self.root.update_idletasks()

    def on_deed_type_change(self, selected_type):
        """
        จัดการการแสดงผล GUI ปรับเปลี่ยนฟิลด์ให้ตรงตามรูปหน้าเอกสารจริง
        เน้นการจัด Layout ของ น.ส.3 (ครุฑดำ)
        """
        if not hasattr(self, "lbl_loc_rawang"):
            return

        # 1. รายชื่อฟิลด์โซน 3 และ 4 ที่ต้องซ่อนเสมอ (เอาเฉพาะ ตำแหน่งที่ดิน และ ทะเบียน)
        z3_z4_fields = [
            "owner_name",
            "owner_nat",
            "owner_house",
            "owner_moo",
            "owner_road",
            "owner_soi",
            "owner_subdist",
            "owner_district",
            "owner_province",
            "issue_area_text",
            "issue_scale",
            "issue_date",
            "issue_officer",
        ]

        if hasattr(self, "lbl_zone_detail"):
            self.lbl_zone_detail.grid_remove()
        if hasattr(self, "lbl_zone_issue"):
            self.lbl_zone_issue.grid_remove()

        for field in z3_z4_fields:
            if hasattr(self, f"lbl_{field}"):
                getattr(self, f"lbl_{field}").grid_remove()
            if hasattr(self, f"ent_{field}"):
                getattr(self, f"ent_{field}").grid_remove()

        # 2. เอาฟิลด์โซน 1 และ 2 ออกจาก Grid ชั่วคราวก่อนจัดเรียงใหม่ทั้งหมด
        z1_z2_fields = [
            "deed_no",
            "deed_vol",
            "deed_page",
            "deed_district",
            "deed_province",
            "loc_rawang",
            "loc_land_no",
            "loc_survey",
            "loc_subdist",
            "owner_house",
            "owner_moo",
        ]
        for field in z1_z2_fields:
            if hasattr(self, f"lbl_{field}"):
                getattr(self, f"lbl_{field}").grid_forget()
            if hasattr(self, f"ent_{field}"):
                getattr(self, f"ent_{field}").grid_forget()

        # 3. จัด Grid Layout ใหม่ให้ตรงกับประเภทเอกสาร
        if selected_type == "น.ส.3 (ครุฑดำ)":
            # --- Layout: น.ส.3 (ครุฑดำ) ---
            # จัดแบบ 2 คอลัมน์ ซ้าย (ที่ดินตั้งอยู่) และ ขวา (ทะเบียน)
            self.lbl_zone_loc.configure(text="📍 ที่ดินตั้งอยู่")
            self.lbl_zone_loc.grid(row=3, column=0, sticky="ew", pady=(5, 10), padx=5)

            self.lbl_zone_doc.configure(text="📄 ทะเบียน")
            self.lbl_zone_doc.grid(
                row=3, column=1, columnspan=2, sticky="ew", pady=(5, 10), padx=5
            )

            # ฝั่งซ้าย: หมู่ที่, ตำบล, อำเภอ, จังหวัด (ยืมช่อง owner_moo มาใช้เป็นหมู่ที่)
            # ✨ เพิ่ม "เนื้อที่:" เข้าไปต่อท้าย
            loc_labels = ["หมู่ที่:", "ตำบล:", "อำเภอ:", "จังหวัด:", "เนื้อที่:"]
            loc_fields = [
                "owner_moo",
                "loc_subdist",
                "deed_district",
                "deed_province",
                "issue_area",
            ]

            for i, (lbl_txt, f_name) in enumerate(zip(loc_labels, loc_fields)):
                getattr(self, f"lbl_{f_name}").configure(text=lbl_txt)
                getattr(self, f"lbl_{f_name}").grid(
                    row=4 + (i * 2), column=0, sticky="w", padx=5
                )
                getattr(self, f"ent_{f_name}").grid(
                    row=5 + (i * 2), column=0, sticky="ew", padx=5, pady=(0, 10)
                )

            # ฝั่งขวา: เล่ม, หน้า, เลขที่
            reg_labels = ["เล่ม:", "หน้า:", "เลขที่:"]
            reg_fields = ["deed_vol", "deed_page", "deed_no"]

            for i, (lbl_txt, f_name) in enumerate(zip(reg_labels, reg_fields)):
                getattr(self, f"lbl_{f_name}").configure(text=lbl_txt)
                getattr(self, f"lbl_{f_name}").grid(
                    row=4 + (i * 2), column=1, sticky="w", padx=5
                )
                getattr(self, f"ent_{f_name}").grid(
                    row=5 + (i * 2),
                    column=1,
                    columnspan=2,
                    sticky="ew",
                    padx=5,
                    pady=(0, 10),
                )

        elif selected_type == "น.ส.3 ก. (ครุฑเขียว)":
            # --- Layout: น.ส.3 ก. ---
            self.lbl_zone_loc.configure(text="📍 ตำแหน่งที่ดิน")
            self.lbl_zone_loc.grid(
                row=3, column=0, columnspan=3, sticky="ew", pady=(5, 10)
            )

            loc_labels = [
                "ตำบล:",
                "อำเภอ:",
                "จังหวัด:",
                "ระวางรูปถ่ายทางอากาศชื่อ:",
                "เนื้อที่:",
            ]
            loc_fields = [
                "loc_subdist",
                "deed_district",
                "deed_province",
                "loc_rawang",
                "issue_area",
            ]
            for i, (lbl_txt, f_name) in enumerate(zip(loc_labels, loc_fields)):
                getattr(self, f"lbl_{f_name}").configure(text=lbl_txt)
                getattr(self, f"lbl_{f_name}").grid(
                    row=4 + (i // 3) * 2, column=i % 3, sticky="w", padx=5
                )
                getattr(self, f"ent_{f_name}").grid(
                    row=5 + (i // 3) * 2,
                    column=i % 3,
                    sticky="ew",
                    padx=5,
                    pady=(0, 10),
                )

            self.lbl_zone_doc.configure(text="📄 ทะเบียน")
            self.lbl_zone_doc.grid(
                row=8, column=0, columnspan=3, sticky="ew", pady=(5, 10)
            )

            reg_labels = [
                "เลขที่:",
                "เล่ม:",
                "หน้า:",
                "เลขที่ดิน:",
                "หมายเลข:",
                "แผ่นที่:",
            ]
            reg_fields = [
                "deed_no",
                "deed_vol",
                "deed_page",
                "loc_land_no",
                "owner_house",
                "loc_survey",
            ]
            for i, (lbl_txt, f_name) in enumerate(zip(reg_labels, reg_fields)):
                getattr(self, f"lbl_{f_name}").configure(text=lbl_txt)
                getattr(self, f"lbl_{f_name}").grid(
                    row=9 + (i // 3) * 2, column=i % 3, sticky="w", padx=5
                )
                getattr(self, f"ent_{f_name}").grid(
                    row=10 + (i // 3) * 2,
                    column=i % 3,
                    sticky="ew",
                    padx=5,
                    pady=(0, 10),
                )

        else:
            # --- Layout: น.ส.4 จ. (ครุฑแดง) ---
            self.lbl_zone_doc.configure(text="📄 ข้อมูลโฉนด (Document Info)")
            self.lbl_zone_doc.grid(
                row=3, column=0, columnspan=3, sticky="ew", pady=(5, 10)
            )

            labels_z1 = ["เลขที่:", "เล่ม:", "หน้า:", "อำเภอ:", "จังหวัด:"]
            fields_z1 = [
                "deed_no",
                "deed_vol",
                "deed_page",
                "deed_district",
                "deed_province",
            ]
            for i, (lbl_txt, f_name) in enumerate(zip(labels_z1, fields_z1)):
                getattr(self, f"lbl_{f_name}").configure(text=lbl_txt)
                getattr(self, f"lbl_{f_name}").grid(
                    row=4 + (i // 3) * 2, column=i % 3, sticky="w", padx=5
                )
                getattr(self, f"ent_{f_name}").grid(
                    row=5 + (i // 3) * 2,
                    column=i % 3,
                    sticky="ew",
                    padx=5,
                    pady=(0, 10),
                )

            self.lbl_zone_loc.configure(text="📍 ตำแหน่งที่ดิน (Location)")
            self.lbl_zone_loc.grid(
                row=8, column=0, columnspan=3, sticky="ew", pady=(5, 10)
            )

            labels_z2 = ["ระวาง:", "เลขที่ดิน:", "หน้าสำรวจ:", "ตำบล:", "เนื้อที่:"]
            fields_z2 = [
                "loc_rawang",
                "loc_land_no",
                "loc_survey",
                "loc_subdist",
                "issue_area",
            ]
            for i, (lbl_txt, f_name) in enumerate(zip(labels_z2, fields_z2)):
                getattr(self, f"lbl_{f_name}").configure(text=lbl_txt)
                getattr(self, f"lbl_{f_name}").grid(
                    row=9 + (i // 3) * 2, column=i % 3, sticky="w", padx=5
                )
                getattr(self, f"ent_{f_name}").grid(
                    row=10 + (i // 3) * 2,
                    column=i % 3,
                    sticky="ew",
                    padx=5,
                    pady=(0, 10),
                )

    def is_id_card_detected(self, frame):
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        # ปรับค่าให้หาบัตรได้ง่ายขึ้น ไม่สนว่าพื้นหลังจะเป็นอะไร
        thresh = cv2.adaptiveThreshold(
            gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 11, 2
        )
        contours, _ = cv2.findContours(
            thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
        )

        for cnt in contours:
            area = cv2.contourArea(cnt)
            # ถ้าพื้นที่เกิน 5,000 และเป็นสี่เหลี่ยม ให้ถือว่าเจอ
            if area > 5000:
                peri = cv2.arcLength(cnt, True)
                approx = cv2.approxPolyDP(cnt, 0.04 * peri, True)
                if len(approx) == 4:
                    return True, None
        return False, None

    # ✨ ฟังก์ชันแก้ทาง AttributeError: สร้างขึ้นมารองรับกรณีระบบเรียกหา open_camera
    def open_camera(self):
        """เป็นตัวเชื่อมส่งต่อไปยังฟังก์ชันเริ่มทำงานของกล้อง"""
        self.start_camera_thread()

    def start_camera_thread(self):
        """เริ่ม thread กล้องและเชื่อมโยงเข้าสู่ลูป update_camera"""
        if self.is_streaming:
            return
        self.is_streaming = True
        self.stable_counter = 0  # รีเซ็ตตัวนับ

        # ปรับ Queue ให้รองรับเฟรมสดใหม่
        self.frame_queue = queue.Queue(maxsize=1)

        camera_url = "http://10.100.101.82:8080/video"
        self.camera_worker = CameraWorker(camera_url, self.frame_queue)
        self.camera_worker.start()

        # เริ่มลูปการทำงาน
        self.update_camera()

    def update_camera(self):
        # 🟢 ย้ายการดักจับ Error มาไว้บนสุดแบบทะลวงฟัน!
        if hasattr(self, "camera_worker") and self.camera_worker.connection_error:
            self.is_streaming = False
            self.camera_worker.connection_error = (
                False  # รีเซ็ตค่าป้องกันมันเด้งซ้ำรัวๆ
            )

            # คืนค่าหน้าจอให้กลับมาเป็นโหมดรอรับรูปลิงก์ปกติ (ไม่ดำมืด)
            self.lbl_original.configure(text="[ กรุณาอัปโหลดรูปภาพ หรือ เปิดกล้อง ]")

            messagebox.showerror(
                "เชื่อมต่อกล้องล้มเหลว",
                "ไม่สามารถเชื่อมต่อกล้อง IP Camera ได้\n\nกรูณาตรวจสอบมือถือหรือแอปพลิเคชันว่าเปิดอยู่ว่าใชIP ตรงกันหรือไม่ครับ/ค่ะ",
            )
            return

        if not self.is_streaming:
            return

        # ✨ ดึงเฟรมภาพล่าสุดจาก Queue มาอัปเดตใส่ตัวแปร
        try:
            while not self.frame_queue.empty():
                self.current_frame = self.frame_queue.get_nowait()
        except queue.Empty:
            pass

        if not hasattr(self, "current_frame") or self.current_frame is None:
            self.root.after(15, self.update_camera)
            return

        frame = self.current_frame.copy()
        display_frame = frame.copy()
        h, w = frame.shape[:2]
        box_w = int(w * 0.75)

        # ✨ ปรับสัดส่วนกล่องให้เข้ากับประเภทเอกสาร
        if self.scan_mode.get() == "title_deed":
            # สัดส่วนกระดาษ A4/B4 แนวนอน (1:1.414)
            box_h = int(box_w / 1.414)
        else:
            # สัดส่วนบัตรประชาชน (1:1.585)
            box_h = int(box_w / 1.585)

        x1 = int((w - box_w) / 2)
        x1 = int((w - box_w) / 2)
        y1 = int((h - box_h) / 2)
        x2 = x1 + box_w
        y2 = y1 + box_h

        overlay = display_frame.copy()
        cv2.rectangle(overlay, (0, 0), (w, y1), (0, 0, 0), -1)
        cv2.rectangle(overlay, (0, y2), (w, h), (0, 0, 0), -1)
        cv2.rectangle(overlay, (0, y1), (x1, y2), (0, 0, 0), -1)
        cv2.rectangle(overlay, (x2, y1), (w, y2), (0, 0, 0), -1)
        cv2.addWeighted(overlay, 0.7, display_frame, 0.3, 0, display_frame)

        roi_color = frame[y1:y2, x1:x2]
        roi_gray = cv2.cvtColor(roi_color, cv2.COLOR_BGR2GRAY)
        norm_color = cv2.normalize(
            roi_color, None, alpha=0, beta=255, norm_type=cv2.NORM_MINMAX
        )
        cb, cg, cr = cv2.split(norm_color)
        color_diff = (
            cv2.mean(cv2.absdiff(cr, cg))[0]
            + cv2.mean(cv2.absdiff(cr, cb))[0]
            + cv2.mean(cv2.absdiff(cg, cb))[0]
        )
        has_color = color_diff > 15.0

        if not hasattr(self, "prev_roi"):
            self.prev_roi = roi_gray
            self.stable_count = 0

        diff = cv2.absdiff(roi_gray, self.prev_roi)
        motion_score = np.mean(diff)
        self.prev_roi = roi_gray
        sharpness = cv2.Laplacian(roi_gray, cv2.CV_64F).var()
        brightness = np.mean(roi_gray)
        edges = cv2.Canny(cv2.GaussianBlur(roi_gray, (5, 5), 0), 50, 150)
        edge_density = np.mean(edges > 0)

        eh, ew = edges.shape
        q1 = np.mean(edges[0 : eh // 2, 0 : ew // 2] > 0)
        q2 = np.mean(edges[0 : eh // 2, ew // 2 : ew] > 0)
        q3 = np.mean(edges[eh // 2 : eh, 0 : ew // 2] > 0)
        q4 = np.mean(edges[eh // 2 : eh, ew // 2 : ew] > 0)

        current_mode = self.scan_mode.get()
        if current_mode == "title_deed":
            is_full_document = (q1 > 0.005) and (q2 > 0.005)
            has_color = True
        elif current_mode == "student_id":
            is_full_document = (q1 > 0.01) or (q2 > 0.01) or (q3 > 0.01) or (q4 > 0.01)
            has_color = color_diff > 10.0
        else:
            is_full_document = (
                (q1 > 0.01) and (q2 > 0.01) and (q3 > 0.01) and (q4 > 0.01)
            )
            has_color = color_diff > 15.0

        # ✨ 1. เพิ่มความเข้มงวด: ลดค่า motion_score ลงมา (จาก 15.0 เหลือ 10.0)
        # แปลว่าถ้ามือขยับนิดเดียว หรือกำลังเลื่อนบัตรอยู่ มันจะไม่ยอมถ่ายแน่นอน
        is_stable = motion_score < 10.0
        is_sharp = sharpness > 80.0
        is_good_lighting = 40 < brightness < 230
        has_content = (edge_density > 0.03) and is_full_document

        # ✨ 1. ลดความเข้มงวดเรื่องมือสั่นลง (จากเดิม 10.0 หรือ 15.0 ให้ขยับเป็น 18.0)
        # มือสั่นได้นิดหน่อย กล้องก็ยังยอมถ่ายให้
        is_stable = motion_score < 18.0
        is_sharp = sharpness > 70.0  # ลดเกณฑ์ความคมชัดลงนิดนึงให้ผ่านง่ายขึ้น
        is_good_lighting = 40 < brightness < 230
        has_content = (edge_density > 0.03) and is_full_document

        # ✨ 2. สะสมแต้มไวขึ้น และถ้าสั่นก็ไม่หักแต้มโหดเกินไป
        if is_stable and is_sharp and is_good_lighting and has_content and has_color:
            self.stable_count += 10  # แต้มพุ่งปรี๊ด
        else:
            self.stable_count = max(0, self.stable_count - 15)  # หักเบาๆ พอ

        # ✨ 3. ลดเป้าหมายลงมา (ใช้เวลาถือนิ่งๆ แค่ประมาณ 0.5 - 1 วินาทีก็ถ่ายเลย)
        target_score = 150

        if self.stable_count >= target_score:
            color = (0, 255, 0)
            msg = "Capturing..."
        elif not has_color:
            color = (0, 0, 255)
            msg = "Color document required!"
        elif not has_content:
            color = (0, 165, 255)
            msg = "Fill document to the frame edges!"
        elif not is_sharp:
            color = (0, 165, 255)
            msg = "Blurry... please focus"
        elif not is_good_lighting:
            color = (0, 0, 255)
            msg = "Adjust lighting"
        elif not is_stable:
            color = (0, 165, 255)
            msg = "Hold still..."
        else:
            color = (50, 205, 50)
            msg = "Perfect! Hold still..."

        line_len = 30
        thick = 3
        cv2.line(display_frame, (x1, y1), (x1 + line_len, y1), color, thick)
        cv2.line(display_frame, (x1, y1), (x1, y1 + line_len), color, thick)
        cv2.line(display_frame, (x2, y1), (x2 - line_len, y1), color, thick)
        cv2.line(display_frame, (x2, y1), (x2, y1 + line_len), color, thick)
        cv2.line(display_frame, (x1, y2), (x1 + line_len, y2), color, thick)
        cv2.line(display_frame, (x1, y2), (x1, y2 - line_len), color, thick)
        cv2.line(display_frame, (x2, y2), (x2 - line_len, y2), color, thick)
        cv2.line(display_frame, (x2, y2), (x2, y2 - line_len), color, thick)

        # ✨ 1. อยากได้ข้อความใหญ่/หนาแค่ไหน มาปรับตัวเลข 2 บรรทัดนี้ที่เดียวจบ!
        my_font_size = 2.5  # <--- ลองเปลี่ยนเป็น 3.0 ถ้าอยากให้ใหญ่เบิ้มๆ อีก
        my_thickness = 4  # <--- ความหนาของเส้นข้อความ

        # คำนวณความกว้างเพื่อจัดให้อยู่กึ่งกลางกรอบ
        text_size = cv2.getTextSize(
            msg, cv2.FONT_HERSHEY_SIMPLEX, my_font_size, my_thickness
        )[0]
        text_x = x1 + (box_w - text_size[0]) // 2

        # ✨ 2. ปรับตำแหน่ง สูง-ต่ำ (แกน Y)
        text_y = (
            y1 - 25
        )  # <--- ถ้าอยากให้ข้อความลอยสูงขึ้นอีก ให้เปลี่ยนเลข 25 เป็น 30 หรือ 40

        # วาดเงาสีดำ (ขอบดำ)
        cv2.putText(
            display_frame,
            msg,
            (text_x, text_y),
            cv2.FONT_HERSHEY_SIMPLEX,
            my_font_size,  # ใช้ตัวแปร
            (0, 0, 0),
            my_thickness + 5,  # ขอบเงาต้องหนากว่าตัวหนังสือจริง
        )
        # วาดข้อความสีหลักทับลงไป
        cv2.putText(
            display_frame,
            msg,
            (text_x, text_y),
            cv2.FONT_HERSHEY_SIMPLEX,
            my_font_size,  # ใช้ตัวแปร
            color,
            my_thickness,  # ใช้ตัวแปร
        )

        progress = min(int((self.stable_count / target_score) * 100), 100)
        if progress > 0:
            bar_w = int(box_w * (progress / 100.0))
            cv2.rectangle(
                display_frame, (x1, y2 + 15), (x1 + bar_w, y2 + 25), color, -1
            )
            cv2.rectangle(
                display_frame, (x1, y2 + 15), (x2, y2 + 25), (200, 200, 200), 1
            )

        if self.stable_count >= target_score:
            self.is_streaming = False
            final_roi = frame[y1:y2, x1:x2]
            _, buffer = cv2.imencode(".jpg", final_roi)
            self.memory_image = buffer.tobytes()
            if self.cap:
                self.cap.release()
                self.cap = None
            self.btn_snapshot.pack_forget()
            self.root.after(300, self.do_ocr)
            return

        cv2image = cv2.cvtColor(display_frame, cv2.COLOR_BGR2RGB)
        img = Image.fromarray(cv2image)
        img.thumbnail((400, 280))
        img_tk = ctk.CTkImage(
            light_image=img, dark_image=img, size=(img.width, img.height)
        )
        self.lbl_original.configure(image=img_tk, text="")
        self.root.after(15, self.update_camera)

    def is_id_card_detected(self, frame):
        # เปลี่ยนเป็นเทาแล้วเช็คแค่คอนทราสต์ง่ายๆ
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        blur = cv2.GaussianBlur(gray, (5, 5), 0)
        edged = cv2.Canny(blur, 50, 150)

        contours, _ = cv2.findContours(
            edged, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
        )

        for cnt in contours:
            # แค่มีพื้นที่เกิน 5000 ก็ถือว่าเจอ (ลดมาตรฐานลงมาให้มันจับเจอแน่ๆ)
            if cv2.contourArea(cnt) > 5000:
                peri = cv2.arcLength(cnt, True)
                approx = cv2.approxPolyDP(cnt, 0.04 * peri, True)
                if len(approx) >= 4:
                    return True, None
        return False, None

    def take_snapshot(self):
        if hasattr(self, "current_frame") and self.current_frame is not None:
            frame = self.current_frame.copy()
            self.is_streaming = False
            self.btn_snapshot.pack_forget()

            # ✨ 1. ปักธงว่ารูปนี้มาจากกล้องสด ห้าม AI ไปตัดขอบซ้ำอีก!
            self.is_from_snapshot = True

            h, w = frame.shape[:2]
            box_w = int(w * 0.75)

            if self.scan_mode.get() == "title_deed":
                box_h = int(box_w / 1.414)
            else:
                box_h = int(box_w / 1.585)

            # 🟢 2. เพิ่ม "ระยะเผื่อขอบ" (Padding) ให้เห็นพื้นหลังและขอบมนสวยๆ
            pad = 80

            x1 = int((w - box_w) / 2) - pad
            y1 = int((h - box_h) / 2) - pad
            x2 = int((w + box_w) / 2) + pad
            y2 = int((h + box_h) / 2) + pad

            # ป้องกันไม่ให้จุดตัดมันทะลุขอบวิดีโอ (ถ้าภาพมันชิดขอบจอเกินไป)
            x1, y1 = max(0, x1), max(0, y1)
            x2, y2 = min(w, x2), min(h, y2)

            # ✨ 3. ตัดภาพ (Crop) จากจุดที่เผื่อระยะไว้แล้ว
            final_roi = frame[y1:y2, x1:x2]

            _, buffer = cv2.imencode(".jpg", final_roi)
            self.memory_image = buffer.tobytes()

            messagebox.showinfo("Success", "บันทึกภาพเรียบร้อย กด Run OCR ได้เลย!")
            self.display_image_from_array(final_roi)

    def upload_file(self):
        if self.is_streaming:
            self.is_streaming = False
            self.btn_snapshot.pack_forget()

        if hasattr(self, "memory_image"):
            del self.memory_image

        # ✨ เพิ่มบรรทัดนี้: แจ้งระบบว่ารูปนี้มาจากการอัปโหลดไฟล์ (ต้องตัดขอบ)
        self.is_from_snapshot = False

        filepath = filedialog.askopenfilename(
            title="เลือกรูปเอกสาร",
            filetypes=[("Image files", "*.png;*.jpg;*.jpeg;*.bmp")],
        )

        if filepath:
            try:
                pil_img = Image.open(filepath)
                pil_img = ImageOps.exif_transpose(pil_img)
                if pil_img.mode == "RGBA":
                    pil_img = pil_img.convert("RGB")
                img_cv = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
                _, buffer = cv2.imencode(".jpg", img_cv)
                self.memory_image = buffer.tobytes()
                self.display_image_from_array(img_cv)
            except Exception as e:
                messagebox.showerror("Error", f"ไม่สามารถเปิดไฟล์รูปภาพได้:\n{str(e)}")

    def crop_id_card(self, img_cv_input, is_from_camera=False):
        """ระบบตัดขอบบัตรอัจฉริยะ ปรับปรุงให้ตัดได้พอดีและปรับจูนง่ายขึ้น"""
        if img_cv_input is None:
            return None

        original = img_cv_input.copy()
        orig_h, orig_w = original.shape[:2]

        if is_from_camera:
            # 🟢 ปรับปรุง Logic กล้องสด
            # 1. ปรับสัดส่วนกล่องให้สมดุล (บัตรไทยมาตรฐานคือ 1.585)
            box_ratio = 1.585
            # กำหนดความกว้างกล่องให้ครอบคลุมบัตร (แนะนำ 0.7 - 0.8)
            box_w = int(orig_w * 0.75)
            box_h = int(box_w / box_ratio)

            # 🛠️ ปรับจูนตรงนี้ถ้าภาพแหว่ง:
            # เพิ่ม padding เล็กน้อยเพื่อให้บัตรมีขอบเหลือ (ป้องกันโดนตัดแหว่ง)
            padding = 20

            # คำนวณจุดกึ่งกลางและชดเชยตำแหน่ง
            offset_x = 0  # ปรับค่านี้เพื่อขยับซ้าย/ขวา
            offset_y = 0  # ปรับค่านี้เพื่อขยับขึ้น/ลง

            x1 = int((orig_w - box_w) / 2) + offset_x
            y1 = int((orig_h - box_h) / 2) + offset_y
            x2, y2 = x1 + box_w, y1 + box_h

            # ตรวจสอบขอบภาพ
            x1, y1 = max(0, x1), max(0, y1)
            x2, y2 = min(orig_w, x2), min(orig_h, y2)

            # ตัดภาพจากจุดที่กำหนด
            warped_card = original[y1:y2, x1:x2]

            # รีไซส์ให้ได้ขนาดมาตรฐานที่ระบบ OCR ต้องการ (กว้าง 800 พิกเซล)
            return cv2.resize(warped_card, (800, int(800 / box_ratio)))

        # 🔵 --- ส่วนดั้งเดิมของโหมดอัปโหลดไฟล์ (Browse) ปล่อยไว้เหมือนเดิม 100% ไม่กระทบแน่นอน ---
        gray_check = cv2.cvtColor(original, cv2.COLOR_BGR2GRAY)
        mean_brightness = np.mean(gray_check)

        if mean_brightness > 200:
            gamma = 2.0
            invGamma = 1.0 / gamma
            table = np.array(
                [((i / 255.0) ** invGamma) * 255 for i in np.arange(0, 256)]
            ).astype("uint8")
            original = cv2.LUT(original, table)

        ratio = orig_h / 600.0
        resized = (
            cv2.resize(original, (int(orig_w / ratio), 600))
            if ratio > 1
            else original.copy()
        )
        ratio = 1.0 if ratio <= 1 else ratio

        gray = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
        total_area = resized.shape[0] * resized.shape[1]
        gray_smooth = cv2.bilateralFilter(gray, 11, 75, 75)
        clahe = cv2.createCLAHE(clipLimit=4.0, tileGridSize=(8, 8))
        gray_clahe = clahe.apply(gray_smooth)

        hsv = cv2.cvtColor(resized, cv2.COLOR_BGR2HSV)
        s_channel = hsv[:, :, 1]
        s_channel = cv2.normalize(s_channel, None, 0, 255, cv2.NORM_MINMAX)

        canny_smooth = cv2.Canny(gray_smooth, 30, 150)
        canny_smooth = cv2.morphologyEx(
            canny_smooth,
            cv2.MORPH_CLOSE,
            cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)),
        )

        kernel_grad = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        gradient = cv2.morphologyEx(gray_clahe, cv2.MORPH_GRADIENT, kernel_grad)
        _, thresh = cv2.threshold(gradient, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)

        kernel_close = cv2.getStructuringElement(cv2.MORPH_RECT, (15, 15))
        closed_edges = cv2.morphologyEx(thresh, cv2.MORPH_CLOSE, kernel_close)
        closed_edges = cv2.dilate(
            closed_edges,
            cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9)),
            iterations=1,
        )

        edges_maps = [
            canny_smooth,
            closed_edges,
            cv2.Canny(cv2.GaussianBlur(s_channel, (5, 5), 0), 20, 100),
            cv2.adaptiveThreshold(
                cv2.medianBlur(gray_clahe, 7),
                255,
                cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                cv2.THRESH_BINARY_INV,
                15,
                3,
            ),
        ]

        def find_best_box():
            conditions = [(1.40, 1.75, 0.04), (1.20, 1.95, 0.03), (1.00, 2.20, 0.02)]
            for min_r, max_r, min_area in conditions:
                max_area_found = 0
                best_box_found = None
                for emap in edges_maps:
                    contours, _ = cv2.findContours(
                        emap.copy(), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
                    )
                    for c in contours:
                        area = cv2.contourArea(c)
                        if (total_area * min_area) < area < (total_area * 0.85):
                            rect = cv2.minAreaRect(c)
                            w, h = rect[1][0], rect[1][1]
                            if w > 0 and h > 0:
                                aspect_ratio = max(w, h) / min(w, h)
                                if min_r < aspect_ratio < max_r:
                                    if area > max_area_found:
                                        max_area_found = area
                                        best_box_found = np.array(cv2.boxPoints(rect))
                if best_box_found is not None:
                    return best_box_found, max_area_found
            return None, 0

        best_box, box_area = find_best_box()

        if best_box is not None:
            best_box = best_box * ratio
            rect_points = np.zeros((4, 2), dtype="float32")
            s = best_box.sum(axis=1)
            rect_points[0] = best_box[np.argmin(s)]
            rect_points[2] = best_box[np.argmax(s)]
            diff = np.diff(best_box, axis=1)
            rect_points[1] = best_box[np.argmin(diff)]
            rect_points[3] = best_box[np.argmax(diff)]

            area_ratio = box_area / total_area
            # ✨ บังคับขยายกรอบออกไปอีก 5-12% เพื่อกวาดเอาขอบขาวและมุมมนของบัตรกลับมา!
            expand_factor = (
                1.12 if area_ratio < 0.40 else 1.08 if area_ratio < 0.85 else 1.05
            )

            center = np.mean(rect_points, axis=0)
            rect_points = center + (rect_points - center) * expand_factor

            tl, tr, br, bl = rect_points
            maxWidth = max(
                int(np.sqrt(((br[0] - bl[0]) ** 2) + ((br[1] - bl[1]) ** 2))),
                int(np.sqrt(((tr[0] - tl[0]) ** 2) + ((tr[1] - tl[1]) ** 2))),
            )
            maxHeight = max(
                int(np.sqrt(((tr[0] - br[0]) ** 2) + ((tr[1] - br[1]) ** 2))),
                int(np.sqrt(((tl[0] - bl[0]) ** 2) + ((tl[1] - bl[1]) ** 2))),
            )

            dst = np.array(
                [
                    [0, 0],
                    [maxWidth - 1, 0],
                    [maxWidth - 1, maxHeight - 1],
                    [0, maxHeight - 1],
                ],
                dtype="float32",
            )
            warped = cv2.warpPerspective(
                original,
                cv2.getPerspectiveTransform(rect_points, dst),
                (maxWidth, maxHeight),
            )
            if maxHeight > maxWidth:
                warped = cv2.rotate(warped, cv2.ROTATE_90_CLOCKWISE)
            return warped

        return original

    def crop_title_deed(self, img_cv_input):
        if img_cv_input is None:
            return None

        original = img_cv_input.copy()
        orig_h, orig_w = original.shape[:2]

        target_long_side = 1100.0
        scale = 1.0
        longest_side = max(orig_h, orig_w)
        if longest_side > target_long_side:
            scale = target_long_side / float(longest_side)
            resized = cv2.resize(
                img_cv_input,
                (int(orig_w * scale), int(orig_h * scale)),
                interpolation=cv2.INTER_AREA,
            )
        else:
            resized = img_cv_input.copy()

        inv_scale = 1.0 / scale

        gray = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
        gray = cv2.normalize(gray, None, 0, 255, cv2.NORM_MINMAX)
        clahe_gray = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8)).apply(gray)
        total_area = resized.shape[0] * resized.shape[1]
        img_center = np.array([resized.shape[1] / 2.0, resized.shape[0] / 2.0])
        max_center_dist = np.linalg.norm(img_center)

        def order_points(points):
            points = np.array(points, dtype="float32")
            ordered = np.zeros((4, 2), dtype="float32")
            s = points.sum(axis=1)
            ordered[0] = points[np.argmin(s)]
            ordered[2] = points[np.argmax(s)]
            diff = np.diff(points, axis=1)
            ordered[1] = points[np.argmin(diff)]
            ordered[3] = points[np.argmax(diff)]
            return ordered

        def expand_points(points, margin=0.025):
            center = points.mean(axis=0)
            expanded = center + (points - center) * (1.0 + margin)
            expanded[:, 0] = np.clip(expanded[:, 0], 0, orig_w - 1)
            expanded[:, 1] = np.clip(expanded[:, 1], 0, orig_h - 1)
            return expanded.astype("float32")

        def score_box(contour):
            area = cv2.contourArea(contour)
            if area < total_area * 0.12:
                return None

            rect = cv2.minAreaRect(contour)
            rect_w, rect_h = rect[1]
            if rect_w <= 0 or rect_h <= 0:
                return None

            rect_area = rect_w * rect_h
            if rect_area < total_area * 0.18 or rect_area > total_area * 0.98:
                return None

            aspect = max(rect_w, rect_h) / min(rect_w, rect_h)
            if not 1.12 <= aspect <= 1.82:
                return None

            extent = area / max(rect_area, 1.0)
            if extent < 0.28:
                return None

            center_dist = np.linalg.norm(np.array(rect[0]) - img_center) / max(
                max_center_dist, 1.0
            )
            aspect_score = 1.0 - min(abs(aspect - 1.414) / 0.45, 1.0)
            area_score = min(rect_area / (total_area * 0.65), 1.0)
            center_score = 1.0 - min(center_dist, 1.0)
            extent_score = min(extent / 0.85, 1.0)
            score = (
                area_score * 0.42
                + aspect_score * 0.24
                + center_score * 0.22
                + extent_score * 0.12
            )

            return score, area, np.float32(cv2.boxPoints(rect))

        def find_deed_boxes(gray_img, mode="normal"):
            if mode == "adaptive":
                thresh = cv2.adaptiveThreshold(
                    cv2.GaussianBlur(gray_img, (5, 5), 0),
                    255,
                    cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                    cv2.THRESH_BINARY_INV,
                    15,
                    4,
                )
                closed = cv2.morphologyEx(
                    thresh,
                    cv2.MORPH_CLOSE,
                    cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7)),
                )
            elif mode == "otsu":
                _, thresh = cv2.threshold(
                    cv2.GaussianBlur(gray_img, (5, 5), 0),
                    0,
                    255,
                    cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU,
                )
                closed = cv2.morphologyEx(
                    thresh,
                    cv2.MORPH_CLOSE,
                    cv2.getStructuringElement(cv2.MORPH_RECT, (11, 11)),
                )
            else:
                edged = cv2.Canny(cv2.GaussianBlur(gray_img, (5, 5), 0), 30, 150)
                closed = cv2.morphologyEx(
                    edged,
                    cv2.MORPH_CLOSE,
                    cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9)),
                )

            contours, _ = cv2.findContours(
                closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
            )

            boxes = []
            for c in contours:
                scored = score_box(c)
                if scored:
                    boxes.append(scored)
            return boxes

        candidates = []
        candidates.extend(find_deed_boxes(gray, "normal"))
        candidates.extend(find_deed_boxes(gray, "adaptive"))
        candidates.extend(find_deed_boxes(clahe_gray, "normal"))
        candidates.extend(find_deed_boxes(clahe_gray, "adaptive"))
        candidates.extend(find_deed_boxes(clahe_gray, "otsu"))

        if not candidates:
            return None

        best_box = sorted(candidates, key=lambda x: x[0], reverse=True)[0][2]
        rect_points = order_points(best_box * inv_scale)
        rect_points = expand_points(rect_points)

        tl, tr, br, bl = rect_points
        maxWidth = max(int(np.linalg.norm(br - bl)), int(np.linalg.norm(tr - tl)))
        maxHeight = max(int(np.linalg.norm(tr - br)), int(np.linalg.norm(tl - bl)))

        if maxWidth < 300 or maxHeight < 300:
            return None

        dst = np.array(
            [
                [0, 0],
                [maxWidth - 1, 0],
                [maxWidth - 1, maxHeight - 1],
                [0, maxHeight - 1],
            ],
            dtype="float32",
        )
        warped = cv2.warpPerspective(
            original,
            cv2.getPerspectiveTransform(rect_points, dst),
            (maxWidth, maxHeight),
        )
        if maxWidth > maxHeight:
            warped = cv2.rotate(warped, cv2.ROTATE_90_CLOCKWISE)

        return warped

    def prepare_title_deed_ocr_image(self, img_cv):
        if img_cv is None:
            return None

        h, w = img_cv.shape[:2]
        target_long_side = 2200.0
        scale = max(1.0, min(2.5, target_long_side / float(max(h, w))))

        if scale > 1.05:
            work = cv2.resize(
                img_cv, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC
            )
        else:
            work = img_cv.copy()

        gray = cv2.cvtColor(work, cv2.COLOR_BGR2GRAY)
        gray = cv2.normalize(gray, None, 0, 255, cv2.NORM_MINMAX)
        denoised = cv2.bilateralFilter(gray, d=5, sigmaColor=35, sigmaSpace=35)
        background = cv2.GaussianBlur(denoised, (0, 0), sigmaX=25, sigmaY=25)
        normalized = cv2.divide(denoised, background, scale=255)
        enhanced = cv2.createCLAHE(clipLimit=2.8, tileGridSize=(8, 8)).apply(normalized)
        kernel = np.array([[0, -0.35, 0], [-0.35, 2.4, -0.35], [0, -0.35, 0]])
        sharpened = cv2.filter2D(enhanced, -1, kernel)

        return cv2.cvtColor(sharpened, cv2.COLOR_GRAY2BGR)

    def enhance_lighting(self, img_cv):
        img_resized = cv2.resize(
            img_cv, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC
        )
        gray = cv2.cvtColor(img_resized, cv2.COLOR_BGR2GRAY)
        mean_brightness = np.mean(gray)
        if mean_brightness > 180:
            gamma = 0.6
            invGamma = 1.0 / gamma
            table = np.array(
                [((i / 255.0) ** invGamma) * 255 for i in np.arange(0, 256)]
            ).astype("uint8")
            gray = cv2.LUT(gray, table)
        elif mean_brightness < 90:
            gamma = 1.5
            invGamma = 1.0 / gamma
            table = np.array(
                [((i / 255.0) ** invGamma) * 255 for i in np.arange(0, 256)]
            ).astype("uint8")
            gray = cv2.LUT(gray, table)
        result = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
        return result

    def clean_old_card_noise(self, img_cv):
        """
        ฟังก์ชันสำหรับซ่อมแซมภาพบัตรเก่า ลบรอยขีดข่วน รอยถลอก และทำให้หมึกชัดขึ้น
        """
        if img_cv is None:
            return None

        # 1. ขยายภาพขึ้น 1.5 เท่า (Upscale) เพื่อดึงตัวหนังสือให้แยกออกจากรอยถลอกได้ชัดขึ้น
        img_resized = cv2.resize(
            img_cv, None, fx=1.5, fy=1.5, interpolation=cv2.INTER_CUBIC
        )

        # 2. ใช้ Bilateral Filter: เกลี่ยรอยขีดข่วนเล็กๆ ให้ละลายเนียนไปกับพื้นหลัง แต่ "ห้าม" ทำขอบตัวหนังสือเบลอ
        smoothed = cv2.bilateralFilter(img_resized, d=9, sigmaColor=75, sigmaSpace=75)

        # 3. ใช้ Sharpening Kernel: เร่งขอบหมึกสีดำที่จาง หรือโดนรอยทับให้เด้งคมชัดขึ้นมาสู้กล้อง
        kernel = np.array([[0, -0.5, 0], [-0.5, 3, -0.5], [0, -0.5, 0]])
        sharpened = cv2.filter2D(smoothed, -1, kernel)

        return sharpened

    def remove_horizontal_lines(self, img_cv, min_line_length=40):
        """
        ฟังก์ชันสำหรับลบเส้นบรรทัดแนวนอนออกจากภาพ
        min_line_length: ความยาวขั้นต่ำของเส้นที่จะถือว่าเป็นเส้นบรรทัด (ปรับจูนได้)
        """
        if img_cv is None:
            return None

        # 1. แปลงภาพเป็น Grayscale
        if len(img_cv.shape) == 3:
            gray = cv2.cvtColor(img_cv, cv2.COLOR_BGR2GRAY)
        else:
            gray = img_cv.copy()

        # 2. ทำ Binarization (แปลงภาพเป็นขาวดำแบบ Inverted)
        # ตัวอักษรและเส้นจะเป็น "สีขาว" ส่วนพื้นหลังจะเป็น "สีดำ"
        thresh = cv2.adaptiveThreshold(
            gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 15, 5
        )

        # 3. สร้าง Horizontal Kernel (กะทัดรัด แนวนอนยาวๆ)
        # ตัวเลข min_line_length คือตัวกำหนดว่าเส้นต้องยาวกี่พิกเซลถึงจะโดนลบ
        horizontal_kernel = cv2.getStructuringElement(
            cv2.MORPH_RECT, (min_line_length, 1)
        )

        # 4. สกัดหาเส้นแนวนอนด้วยการทำ Morphology (Opening)
        detected_lines = cv2.morphologyEx(
            thresh, cv2.MORPH_OPEN, horizontal_kernel, iterations=2
        )

        # 5. ขยายขนาดเส้นที่จับได้นิดหน่อย (Dilate) เพื่อให้คลุมรอยเปื้อนรอบๆ เส้น
        dilate_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
        detected_lines_dilated = cv2.dilate(detected_lines, dilate_kernel, iterations=1)

        # 6. ลบเส้นออกจากภาพต้นฉบับ
        # แนะนำให้ใช้เทคนิค Inpaint แทนการทาสีขาวทับดื้อๆ เพราะมันจะช่วย "ซ่อม"
        # เส้นของตัวเลขที่หายไปตอนโดนเส้นบรรทัดทับให้กลับมาเชื่อมติดกันเนียนขึ้น
        result = cv2.inpaint(
            img_cv, detected_lines_dilated, inpaintRadius=3, flags=cv2.INPAINT_TELEA
        )

        return result

    def check_is_real_card(self, image_cv):
        h, w = image_cv.shape[:2]
        center_roi = image_cv[int(h * 0.2) : int(h * 0.8), int(w * 0.2) : int(w * 0.8)]
        hsv_img = cv2.cvtColor(center_roi, cv2.COLOR_BGR2HSV)
        mean_saturation = np.mean(hsv_img[:, :, 1])
        mean_brightness = np.mean(hsv_img[:, :, 2])
        norm_img = cv2.normalize(
            center_roi, None, alpha=0, beta=255, norm_type=cv2.NORM_MINMAX
        )
        b, g, r = cv2.split(norm_img)
        total_color_diff = (
            cv2.mean(cv2.absdiff(r, g))[0]
            + cv2.mean(cv2.absdiff(r, b))[0]
            + cv2.mean(cv2.absdiff(g, b))[0]
        )

        if mean_brightness > 180.0:
            if mean_saturation < 10.0 and total_color_diff < 10.0:
                return False
        else:
            # 🟢 ปรับเพิ่มเกณฑ์ Saturation และ Color Diff เพื่อดักจับสำเนาขาวดำที่ติด Noise สีได้แม่นขึ้น
            if mean_saturation < 25.0 or total_color_diff < 20.0:
                return False
        return True

    # ✨ อัปเกรด: แยกประสาทสัมผัสการตรวจจับตามประเภทเอกสาร
    def check_is_photocopy(self, image_cv, mode="id_card"):
        if image_cv is None:
            return False

        h, w = image_cv.shape[:2]

        # 🟢 ด่านที่ 1: ตรวจจับ "สีขาว-ดำ" (Color Check)
        # โฉนดของจริงต้องมีสี (กระดาษเหลือง/ครุฑ/ตรายาง) ถ้ามาเป็นขาวดำ = สำเนา 100%
        center_roi = image_cv[int(h * 0.2) : int(h * 0.8), int(w * 0.2) : int(w * 0.8)]
        hsv_img = cv2.cvtColor(center_roi, cv2.COLOR_BGR2HSV)
        mean_saturation = np.mean(hsv_img[:, :, 1])

        norm_img = cv2.normalize(
            center_roi, None, alpha=0, beta=255, norm_type=cv2.NORM_MINMAX
        )
        b, g, r = cv2.split(norm_img)
        total_color_diff = (
            cv2.mean(cv2.absdiff(r, g))[0]
            + cv2.mean(cv2.absdiff(r, b))[0]
            + cv2.mean(cv2.absdiff(g, b))[0]
        )

        # ถ้าค่าความสดของสีต่ำมาก = เป็นภาพถ่ายเอกสารขาวดำ
        if mean_saturation < 15.0 and total_color_diff < 15.0:
            return True

        # 🟢 ด่านที่ 2: แยกทางตามประเภทเอกสาร
        if mode == "title_deed":
            # หากเป็น "โฉนดที่ดิน" และรอดด่านขาว-ดำด้านบนมาได้ (แปลว่ามีสี)
            # ให้ถือว่าเป็น "ของจริง" เลย! ไม่ต้องไปหาเส้นทแยงมุมให้เสียเวลา
            return False

        # 🟢 ด่านที่ 3: เฉพาะ "บัตรประชาชน" เท่านั้นที่ต้องมาหา "เส้นขีดคร่อมสำเนา"
        margin_y = int(h * 0.25)
        margin_x = int(w * 0.25)
        safe_zone_img = image_cv[margin_y : h - margin_y, margin_x : w - margin_x]

        sh, sw = safe_zone_img.shape[:2]
        ratio = 800.0 / float(sw)
        resized = cv2.resize(safe_zone_img, (800, int(sh * ratio)))

        gray = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
        blur = cv2.GaussianBlur(gray, (7, 7), 0)
        edges = cv2.Canny(blur, 80, 200, apertureSize=3)

        min_len = int(800 * 0.45)
        lines = cv2.HoughLinesP(
            edges, 1, np.pi / 180, threshold=120, minLineLength=min_len, maxLineGap=40
        )

        diagonal_count = 0
        if lines is not None:
            for line in lines:
                x1, y1, x2, y2 = line[0]
                angle = np.degrees(np.arctan2(y2 - y1, x2 - x1))
                # หากเจอเส้นขีดคร่อมทแยงมุม
                if 20 < abs(angle) < 70 or 110 < abs(angle) < 160:
                    diagonal_count += 1
                    if diagonal_count >= 1:
                        return True

        return False

    def extract_face(self, image_cv):
        gray = cv2.cvtColor(image_cv, cv2.COLOR_BGR2GRAY)
        face_cascade = cv2.CascadeClassifier(
            cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        )
        faces = face_cascade.detectMultiScale(
            gray, scaleFactor=1.1, minNeighbors=5, minSize=(100, 100)
        )

        if len(faces) > 0:
            # กรณีที่ 1: AI ตรวจเจอใบหน้าตามปกติ
            faces = sorted(faces, key=lambda x: x[2] * x[3], reverse=True)
            x, y, w, h = faces[0]
            pad_left = int(w * 0.45)
            pad_right = int(w * 0.45)
            pad_top = int(h * 0.45)
            pad_bottom = int(h * 1.0)
            y1 = max(0, y - pad_top)
            y2 = min(image_cv.shape[0], y + h + pad_bottom)
            x1 = max(0, x - pad_left)
            x2 = min(image_cv.shape[1], x + w + pad_right)
            self.face_image_cv = image_cv[y1:y2, x1:x2]
            return True
        else:
            # ✨ กรณีที่ 2: เพิ่ม Fallback ถ้า AI หาไม่เจอ ให้กะระยะตัดจากสัดส่วนบัตรเลย!
            img_h, img_w = image_cv.shape[:2]
            y1 = int(img_h * 0.15)  # ตัดจากขอบบนลงมา 15%
            y2 = int(img_h * 0.90)  # ตัดถึงขอบล่าง 90%
            x1 = int(img_w * 0.63)  # เริ่มจากซ้ายไปขวาที่ 63%
            x2 = int(img_w * 0.95)  # สิ้นสุดที่ขอบขวา 95%

            self.face_image_cv = image_cv[y1:y2, x1:x2]
            return True  # คืนค่า True เสมอ เพื่อให้มั่นใจว่าได้รูปส่งไปเซฟแน่นอน

    def do_ocr(self):
        # 🟢 แก้ไขตรงนี้: เพิ่มการดึงภาพจาก current_frame หาก memory_image ยังว่าง
        if not hasattr(self, "memory_image") or not self.memory_image:
            if hasattr(self, "current_frame") and self.current_frame is not None:
                # ถ้ามีรูปใน current_frame ให้แปลงเป็น buffer ให้ทันที
                _, buffer = cv2.imencode(".jpg", self.current_frame)
                self.memory_image = buffer.tobytes()
            else:
                # ถ้าไม่มีทั้งคู่ค่อยแจ้งเตือน
                messagebox.showwarning(
                    "คำเตือน", "กรุณาเลือกรูปภาพ หรือเปิดกล้องถ่ายภาพก่อนครับ"
                )
                return

        self.btn_ocr.configure(text="⏳ กำลังประมวลผล...", state="disabled")
        self.root.update()

        try:
            current_mode = self.scan_mode.get()
            side = getattr(self, "deed_side", tk.StringVar(value="front")).get()

            # 🧹 ล้างข้อมูลเก่า
            if current_mode == "title_deed":
                if side == "front":
                    for field in self.deed_fields[:23]:
                        if hasattr(self, f"ent_{field}"):
                            getattr(self, f"ent_{field}").delete(0, "end")
                else:
                    for field in self.deed_fields[23:]:
                        if hasattr(self, f"ent_{field}"):
                            getattr(self, f"ent_{field}").delete(0, "end")
            else:
                for entry in [
                    self.ent_id,
                    self.ent_prefix_th,
                    self.ent_name_th,
                    self.ent_lastname_th,
                    self.ent_prefix_en,
                    self.ent_name_en,
                    self.ent_lastname_en,
                    self.ent_dob,
                    self.ent_religion,
                    self.ent_issue,
                    self.ent_expiry,
                ]:
                    entry.delete(0, "end")
                self.txt_address.delete("1.0", "end")

            nparr = np.frombuffer(self.memory_image, np.uint8)
            img_cv = cv2.imdecode(nparr, cv2.IMREAD_COLOR)

            # ✨ 1. เพิ่มบรรทัดนี้: เก็บภาพต้นฉบับไว้เผื่อใช้งาน
            original_img_cv = img_cv.copy()

            # ✨ 2. ประกาศตัวแปรดักไว้ก่อนกันเหนียว! (แก้ Error cropped_img)
            cropped_img = None

            # ✂️ ขั้นที่ 1: ให้ระบบตัดขอบบัตร (Crop) เอาฉากหลังโต๊ะ/คีย์บอร์ดทิ้งไปก่อนเลย!
            if current_mode in ["id_card", "driving_license", "student_id"]:
                # เช็คว่ารูปนี้มากจากกล้อง (Snapshot) หรือไม่
                is_camera = getattr(self, "is_from_snapshot", False)
                cropped_img = self.crop_id_card(img_cv, is_from_camera=is_camera)
            elif current_mode == "title_deed":
                cropped_img = self.crop_title_deed(img_cv)

            if cropped_img is not None:
                img_cv = cropped_img

            color_cropped_img = img_cv.copy()
            ocr_target_img = img_cv.copy()
            img_h, img_w = img_cv.shape[:2]  # เก็บขนาดภาพไว้ใช้กับ ROI

            # 🚨 ขั้นที่ 2: ด่านตรวจสำเนา (ตรวจหลังจากภาพเหลือแค่ตัวบัตรเพียวๆ แล้ว)
            # ========================================================
            # ✨ 1. ให้ระบบเช็กว่าเป็นสำเนาหรือไม่ แล้วจำค่าไว้ก่อน
            is_photocopy = self.check_is_photocopy(img_cv, current_mode)

            # ✨ 2. บล็อกทันที "เฉพาะ" โหมดบัตรประชาชน (ส่วนโฉนดปล่อยให้ทะลุไปหา AI เพื่อเช็กหน้า/หลังก่อน!)
            if is_photocopy and current_mode != "title_deed":
                messagebox.showerror(
                    "แจ้งเตือนความปลอดภัย",
                    "ระบบตรวจพบว่าภาพดังกล่าวเป็นสำเนาเอกสาร\n\nเพื่อความปลอดภัยและข้อกำหนดในการประมวลผล กรุณาใช้เอกสารต้นฉบับในการสแกนเท่านั้น",
                )
                self.clear_data(keep_image=True)
                self.btn_ocr.configure(
                    text="🚀 ประมวลผลข้อมูล (Run OCR)", state="normal"
                )
                return
            # ========================================================

            # ========================================================
            # ✨ 0. เตรียมรูปภาพส่งให้ AI อ่าน
            # ========================================================
            if current_mode == "id_card":
                # ✨ เปลี่ยนมาส่งรูปสีที่เพิ่งถูก Crop เสร็จใหม่ๆ (img_cv) ไปให้ AI เลย
                # ไม่ต้องผ่าน clean_old_card_noise แล้ว เพื่อรักษาหัวม้วนของตัวอักษรไว้
                _, buffer = cv2.imencode(
                    ".png", img_cv, [cv2.IMWRITE_PNG_COMPRESSION, 0]
                )
            elif current_mode == "title_deed":
                ocr_target_img = self.prepare_title_deed_ocr_image(img_cv)
                if ocr_target_img is None:
                    ocr_target_img = img_cv
                _, buffer = cv2.imencode(
                    ".png", ocr_target_img, [cv2.IMWRITE_PNG_COMPRESSION, 0]
                )
            else:
                _, buffer = cv2.imencode(
                    ".jpg", original_img_cv, [cv2.IMWRITE_JPEG_QUALITY, 95]
                )

            vision_content = buffer.tobytes()

            # (ลบโค้ด if / else เก่าของโหมดนี้ทิ้งไปเลยนะ ใช้แค่นี้พอ)

            full_gray_display = self.enhance_lighting(img_cv)
            gray_display = cv2.cvtColor(full_gray_display, cv2.COLOR_GRAY2BGR)
            # self.display_image_from_array(gray_display)

            if current_mode == "id_card":
                self.extract_face(color_cropped_img)

            image_vision = vision.Image(content=vision_content)
            image_context = vision.ImageContext(language_hints=["th", "en"])
            response = self.client.document_text_detection(
                image=image_vision, image_context=image_context
            )

            if response.error.message:
                raise Exception(f"Google Vision API Error: {response.error.message}")

            texts = response.text_annotations
            raw_text = texts[0].description if texts else ""

            if not raw_text.strip():
                messagebox.showwarning(
                    "แจ้งเตือน", "ภาพไม่ชัดเจน รบกวนถ่ายหรืออัปโหลดใหม่อีกครั้งครับ/ค่ะ"
                )
                return

            elif current_mode == "id_card":
                if (
                    "โฉนดที่ดิน" in raw_text
                    or "หนังสือสำคัญแสดงกรรมสิทธิ์" in raw_text
                    or "ระวางรูปถ่าย" in raw_text
                ):
                    messagebox.showerror(
                        "แจ้งเตือนการใช้งาน",
                        "ระบบตรวจพบว่าเป็น 'โฉนดที่ดิน'\n\nกรุณาเลือกประเภทเอกสารเป็น 'สแกนโฉนดที่ดิน'",
                    )
                    self.clear_data(keep_image=True)
                    self.btn_ocr.configure(
                        text="🚀 ประมวลผลข้อมูล (Run OCR)", state="normal"
                    )
                    return

                if (
                    "สำเนา" in raw_text
                    or "สำเนาถูกต้อง" in raw_text
                    or "copy" in raw_text.lower()
                ):
                    messagebox.showerror(
                        "แจ้งเตือนความปลอดภัย",
                        "ระบบตรวจพบว่าเป็น 'สำเนาบัตรประชาชน'\n\nกรุณาใช้ 'บัตรประชาชนตัวจริง' ในการสแกนเท่านั้นครับ/ค่ะ",
                    )
                    self.clear_data(keep_image=True)
                    self.btn_ocr.configure(
                        text="🚀 ประมวลผลข้อมูล (Run OCR)", state="normal"
                    )
                    return

                # ดักจับ บัตรนักศึกษา หรือ บัตรพนักงาน
                if (
                    "นักศึกษา" in raw_text
                    or "student" in raw_text.lower()
                    or "มหาวิทยาลัย" in raw_text
                    or "university" in raw_text.lower()
                    or "วิทยาลัย" in raw_text
                    or "บัตรพนักงาน" in raw_text  # ✨ แก้ให้เจาะจงขึ้น
                    or "บัตรประจำตัวพนักงาน" in raw_text
                ):
                    messagebox.showerror(
                        "แจ้งเตือนการใช้งาน",
                        "ระบบตรวจพบว่าเป็น 'บัตรประจำตัวนักศึกษา/พนักงาน'\n\nกรุณาใช้ 'บัตรประจำตัวประชาชน' ในการสแกนเท่านั้นครับ/ค่ะ",
                    )
                    self.clear_data(keep_image=True)
                    self.btn_ocr.configure(
                        text="🚀 ประมวลผลข้อมูล (Run OCR)", state="normal"
                    )
                    return

                # ดักจับ ใบอนุญาตขับรถ (ใบขับขี่)
                if (
                    "ใบอนุญาตขับรถ" in raw_text
                    or "driving license" in raw_text.lower()
                    or "กรมการขนส่ง" in raw_text
                ):
                    messagebox.showerror(
                        "แจ้งเตือนการใช้งาน",
                        "ระบบตรวจพบว่าเป็น 'ใบอนุญาตขับรถ'\n\nกรุณาใช้ 'บัตรประจำตัวประชาชน' ในการสแกนเท่านั้นครับ/ค่ะ",
                    )
                    self.clear_data(keep_image=True)
                    self.btn_ocr.configure(
                        text="🚀 ประมวลผลข้อมูล (Run OCR)", state="normal"
                    )
                    return

                # ดักจับ บัตร ATM / บัตรเครดิต / บัตรธนาคาร
                if (
                    "atm" in raw_text.lower()
                    or "debit" in raw_text.lower()
                    or "credit" in raw_text.lower()
                    or "visa" in raw_text.lower()
                    or "mastercard" in raw_text.lower()
                    or "ธนาคาร" in raw_text
                    or "bank" in raw_text.lower()
                ):
                    messagebox.showerror(
                        "แจ้งเตือนการใช้งาน",
                        "ระบบตรวจพบว่าเป็น 'บัตรธนาคาร หรือ บัตรเครดิต'\n\nกรุณาใช้ 'บัตรประจำตัวประชาชน' ในการสแกนเท่านั้นครับ/ค่ะ",
                    )
                    self.clear_data(keep_image=True)
                    self.btn_ocr.configure(
                        text="🚀 ประมวลผลข้อมูล (Run OCR)", state="normal"
                    )
                    return
                is_real = self.check_is_real_card(original_img_cv)
                if not is_real:
                    messagebox.showerror(
                        "แจ้งเตือนความปลอดภัย",
                        "ระบบไม่สามารถทำรายการได้\n\nกรุณาใช้ 'บัตรประชาชนตัวจริง' ในการสแกนเท่านั้น",
                    )
                    self.clear_data(keep_image=True)
                    self.btn_ocr.configure(
                        text="🚀 ประมวลผลข้อมูล (Run OCR)", state="normal"
                    )
                    return

                # ========================================================
                # 🔄 2. หมุนภาพอัตโนมัติ (เทคนิค Anchor + Matrix Mapping)
                # ========================================================
                if len(texts) > 1:
                    top_anchor = None
                    bottom_anchor = None

                    # 1. หาตำแหน่งคำบอกทิศทางจากภาพต้นฉบับ
                    for word in texts[1:]:
                        desc = word.description
                        if any(
                            k in desc for k in ["ประชาชน", "National", "Identification"]
                        ):
                            if top_anchor is None:
                                top_anchor = word.bounding_poly.vertices[0]
                        if any(
                            k in desc
                            for k in [
                                "ศาสนา",
                                "Religion",
                                "เจ้าพนักงาน",
                                "Issue",
                                "หมดอายุ",
                            ]
                        ):
                            bottom_anchor = word.bounding_poly.vertices[0]

                    if top_anchor and bottom_anchor:
                        dx = bottom_anchor.x - top_anchor.x
                        dy = bottom_anchor.y - top_anchor.y
                        card_angle = np.degrees(np.arctan2(dy, dx))

                        # 2. เช็คว่าภาพถูกฟังก์ชัน crop ตัดมาจนเป็นแนวนอนแล้วหรือยัง
                        img_h, img_w = img_cv.shape[:2]
                        is_landscape = img_w >= img_h

                        needs_update = False

                        if is_landscape:
                            # 🚨 ภาพผ่านการ Crop มาแล้ว (ถูกบังคับเป็นแนวนอนเสมอ)
                            # ถ้าต้นฉบับเดิม 'ตะแคงขวา' (180) หรือ 'กลับหัว' (-90) ภาพหลัง crop จะออกมากลับหัวเสมอ
                            if (card_angle >= 135 or card_angle <= -135) or (
                                -135 < card_angle < -45
                            ):
                                img_cv = cv2.rotate(img_cv, cv2.ROTATE_180)
                                color_cropped_img = cv2.rotate(
                                    color_cropped_img, cv2.ROTATE_180
                                )
                                needs_update = True
                            # ถ้ามุมเดิมคือ 0 หรือ 90 ภาพหลัง crop จะตั้งตรงสวยงามอยู่แล้ว ไม่ต้องหมุนเพิ่ม!
                        else:
                            # 🚨 ภาพไม่ได้ผ่านการ Crop ให้หมุนตามองศาปกติ
                            if -135 < card_angle < -45:  # กลับหัว
                                img_cv = cv2.rotate(img_cv, cv2.ROTATE_180)
                                color_cropped_img = cv2.rotate(
                                    color_cropped_img, cv2.ROTATE_180
                                )
                                needs_update = True
                            elif -45 <= card_angle <= 45:  # ตะแคงซ้าย -> ต้องหมุนขวา 90
                                img_cv = cv2.rotate(img_cv, cv2.ROTATE_90_CLOCKWISE)
                                color_cropped_img = cv2.rotate(
                                    color_cropped_img, cv2.ROTATE_90_CLOCKWISE
                                )
                                needs_update = True
                            elif (
                                card_angle >= 135 or card_angle <= -135
                            ):  # ตะแคงขวา -> ต้องหมุนซ้าย 90
                                img_cv = cv2.rotate(
                                    img_cv, cv2.ROTATE_90_COUNTERCLOCKWISE
                                )
                                color_cropped_img = cv2.rotate(
                                    color_cropped_img, cv2.ROTATE_90_COUNTERCLOCKWISE
                                )
                                needs_update = True

                        if needs_update:
                            img_h, img_w = img_cv.shape[:2]  # อัปเดตขนาดภาพใหม่หลังหมุน
                            if current_mode == "id_card":
                                self.extract_face(color_cropped_img)

            if current_mode == "title_deed":
                # 🛡️ ด่าน 1: ดักจับด้วยคีย์เวิร์ดของบัตร ปชช. ที่ครอบคลุมขึ้น
                id_keywords = [
                    "บัตรประจำตัว",
                    "บัตรประจําตัว",
                    "ประชาชน",
                    "national",
                    "identification",
                    "สำเนา",
                    "สําเนา",
                    "วันเกิด",
                    "ศาสนา",
                ]
                if any(k in raw_text.lower() for k in id_keywords):
                    messagebox.showerror(
                        "ระบบป้องกัน",
                        "ระบบตรวจพบเอกสารประเภท 'บัตรประจำตัวประชาชน' หรือ 'สำเนาเอกสาร'\n\nโหมดการทำงานนี้รองรับเฉพาะการสแกน 'โฉนดที่ดิน' เท่านั้น กรุณาตรวจสอบเอกสารและทำรายการใหม่อีกครั้งครับ/ค่ะ",
                    )
                    self.clear_data(keep_image=True)
                    self.btn_ocr.configure(
                        text="🚀 ประมวลผลข้อมูล (Run OCR)", state="normal"
                    )
                    return

                # 🛡️ ด่าน 2: ดักจับใบหน้าคน (ไม้ตายสุดยอด!)
                gray_for_face = cv2.cvtColor(original_img_cv, cv2.COLOR_BGR2GRAY)
                face_cascade = cv2.CascadeClassifier(
                    cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
                )
                faces = face_cascade.detectMultiScale(
                    gray_for_face, scaleFactor=1.1, minNeighbors=5, minSize=(60, 60)
                )

                if len(faces) > 0:
                    messagebox.showerror(
                        "ระบบป้องกัน",
                        "ระบบตรวจพบ 'รูปถ่ายใบหน้าบุคคล' บนเอกสาร\n\nโฉนดที่ดินต้องไม่มีรูปหน้าคน กรุณาอัปโหลดเอกสารให้ถูกต้องครับ",
                    )
                    self.clear_data(keep_image=True)
                    self.btn_ocr.configure(
                        text="🚀 ประมวลผลข้อมูล (Run OCR)", state="normal"
                    )
                    return
                # 👇👇👇 ให้เพิ่มโค้ด "ด่านตรวจสอบหน้า-หลัง" ตรงนี้เลยค่ะ 👇👇👇
                # 🛡️ ด่าน 3: ดักจับการสแกนผิดหน้าโฉนด (เช็กไวและชัวร์ด้วยข้อความจาก Google Vision)
                if side == "front" and (
                    "สารบัญจดทะเบียน" in raw_text or "ประเภทการจดทะเบียน" in raw_text
                ):
                    messagebox.showerror(
                        "สแกนผิดด้าน!",
                        "ระบบตรวจพบว่ารูปภาพที่คุณอัปโหลดคือ 'ด้านหลัง' (สารบัญจดทะเบียน)\n\nกรุณาเปลี่ยนตัวเลือกเป็น '🔄 สแกนด้านหลัง (สารบัญจดทะเบียน)' ก่อนกดสแกนครับ/ค่ะ",
                    )
                    self.clear_data(keep_image=True)
                    self.btn_ocr.configure(
                        text="🚀 ประมวลผลข้อมูล (Run OCR)", state="normal"
                    )
                    return

                if side == "back" and (
                    "โฉนดที่ดิน" in raw_text or "หนังสือรับรองการทำประโยชน์" in raw_text
                ):
                    messagebox.showerror(
                        "สแกนผิดด้าน!",
                        "ระบบตรวจพบว่ารูปภาพที่คุณอัปโหลดคือ 'ด้านหน้า' ข้อมูลโฉนด\n\nกรุณาเปลี่ยนตัวเลือกเป็น '📄 สแกนด้านหน้า (ข้อมูลโฉนด)' ก่อนกดสแกนครับ/ค่ะ",
                    )
                    self.clear_data(keep_image=True)
                    self.btn_ocr.configure(
                        text="🚀 ประมวลผลข้อมูล (Run OCR)", state="normal"
                    )
                    return
                # 👆👆👆 จบการเพิ่มโค้ด 👆👆👆

                # 🟢 ✨ อัปเกรดระบบดักจับการเลือกประเภทโฉนดผิด (แยก ครุฑแดง, เขียว, ดำ ชัดเจน) ✨ 🟢
                if side == "front":
                    selected_type = getattr(self, "opt_deed_type").get()

                # 🟢 ✨ อัปเกรดระบบดักจับการเลือกประเภทโฉนดผิด (แยก ครุฑแดง, เขียว, ดำ ชัดเจน) ✨ 🟢
                if side == "front":
                    selected_type = getattr(self, "opt_deed_type").get()

                    # 1. กรณีผู้ใช้เลือกเป็น "น.ส.4 จ. (ครุฑแดง)"
                    if selected_type == "น.ส.4 จ. (โฉนดครุฑแดง)":
                        if (
                            "หนังสือรับรองการทำประโยชน์" in raw_text
                            or "น.ส. ๓" in raw_text
                            or "น.ส.3" in raw_text
                        ):
                            messagebox.showerror(
                                "ประเภทเอกสารไม่ตรงกัน",
                                "ท่านได้เลือก 'น.ส.4 จ.' แต่ระบบพบว่าเป็น 'น.ส.3'\n\nกรุณาเปลี่ยนประเภทให้ถูกต้องครับ/ค่ะ",
                            )
                            self.clear_data(keep_image=True)
                            self.btn_ocr.configure(
                                text="🚀 ประมวลผลข้อมูล (Run OCR)", state="normal"
                            )
                            return

                    # 2. กรณีผู้ใช้เลือกเป็น "น.ส.3 ก. (ครุฑเขียว)"
                    elif selected_type == "น.ส.3 ก. (ครุฑเขียว)":
                        if (
                            "โฉนดที่ดิน" in raw_text
                            or "น.ส. ๔" in raw_text
                            or "น.ส.4" in raw_text
                        ):
                            messagebox.showerror(
                                "ประเภทเอกสารไม่ตรงกัน",
                                "ท่านได้เลือกประเภทเป็น 'น.ส.3 ก. (ครุฑเขียว)'\n\nแต่ระบบตรวจพบว่าเอกสารนี้คือ 'โฉนดที่ดิน (น.ส.4 จ.)'\nกรุณาเปลี่ยนประเภทให้ถูกต้องครับ/ค่ะ",
                            )
                            self.clear_data(keep_image=True)
                            self.btn_ocr.configure(
                                text="🚀 ประมวลผลข้อมูล (Run OCR)", state="normal"
                            )
                            return

                    # 3. กรณีผู้ใช้เลือกเป็น "น.ส.3 (ครุฑดำ)"
                    elif selected_type == "น.ส.3 (ครุฑดำ)":
                        if (
                            "โฉนดที่ดิน" in raw_text
                            or "น.ส. ๔" in raw_text
                            or "น.ส.4" in raw_text
                        ):
                            messagebox.showerror(
                                "ประเภทเอกสารไม่ตรงกัน",
                                "คุณเลือกประเภทเป็น 'น.ส.3 (ครุฑดำ)'\n\nแต่ระบบตรวจพบว่าเอกสารนี้คือ 'โฉนดที่ดิน (น.ส.4 จ.)'\nกรุณาเปลี่ยนประเภทให้ถูกต้องครับ",
                            )
                            self.clear_data(keep_image=True)
                            self.btn_ocr.configure(
                                text="🚀 ประมวลผลข้อมูล (Run OCR)", state="normal"
                            )
                            return
                        # ✨ ดักจับจุดนี้! เลือกครุฑดำ แต่ระบบดันเจอคำว่า "ก." หรือ "ระวางรูปถ่าย"
                        elif (
                            "น.ส. ๓ ก." in raw_text
                            or "น.ส.3 ก." in raw_text
                            or "ระวางรูปถ่ายทางอากาศ" in raw_text
                        ):
                            messagebox.showerror(
                                "ประเภทเอกสารไม่ตรงกัน",
                                "คุณเลือกประเภทเป็น 'น.ส.3 (ครุฑดำ)'\n\nแต่ระบบตรวจพบว่าเอกสารนี้คือ 'น.ส.3 ก. (ครุฑเขียว)'\nกรุณาเปลี่ยน Dropdown เป็น 'น.ส.3 ก.' ให้ถูกต้องครับ",
                            )
                            self.clear_data(keep_image=True)
                            self.btn_ocr.configure(
                                text="🚀 ประมวลผลข้อมูล (Run OCR)", state="normal"
                            )
                            return
                # 🟢 ✨ สิ้นสุดส่วนที่อัปเกรด ✨ 🟢

            elif current_mode == "id_card":
                # ✨ 2.1 เพิ่มคีย์เวิร์ดดักโฉนดให้แม่นขึ้น
                if (
                    "โฉนดที่ดิน" in raw_text
                    or "หนังสือสำคัญแสดงกรรมสิทธิ์" in raw_text
                    or "ระวางรูปถ่าย" in raw_text
                ):
                    messagebox.showerror(
                        "แจ้งเตือนการใช้งาน",
                        "ระบบตรวจพบว่าเป็น 'โฉนดที่ดิน'\n\nกรุณาเลือกประเภทเอกสารเป็น 'สแกนโฉนดที่ดิน'",
                    )
                    self.clear_data(keep_image=True)
                    self.btn_ocr.configure(
                        text="🚀 ประมวลผลข้อมูล (Run OCR)", state="normal"
                    )
                    return

                # ✨ โชว์ภาพที่ประมวลผลเสร็จแล้วตรงนี้ (หลังจากมั่นใจแล้วว่าถูกโหมดแน่นอน)
            final_gray = self.enhance_lighting(img_cv)
            self.display_image_from_array(cv2.cvtColor(final_gray, cv2.COLOR_GRAY2BGR))

            # ========================================================
            # ✨ 6. ประมวลผลโฉนดที่ดิน (ปรับปรุงตาม Requirement น.ส.4 จ.)
            # ========================================================
            if current_mode == "title_deed":
                img_h, img_w = img_cv.shape[:2]
                selected_type = self.opt_deed_type.get()

                if side == "front":
                    # ✨ 1. อัปเกรดฟังก์ชันแต่งภาพ: ลบเทปแบบปลอดภัย (ไม่ลบหมึกจาง)
                    def enhance_handwriting(img_zone):
                        img_res = cv2.resize(
                            img_zone,
                            None,
                            fx=2.5,
                            fy=2.5,
                            interpolation=cv2.INTER_CUBIC,
                        )
                        gray = cv2.cvtColor(img_res, cv2.COLOR_BGR2GRAY)

                        # ละลายเทปกาวสีเทาให้กลายเป็นสีขาว
                        bg_blur = cv2.GaussianBlur(gray, (45, 45), 0)
                        divided = cv2.divide(gray, bg_blur, scale=255)

                        # ดึงคอนทราสต์ให้หมึกจางๆ ใต้เทปเข้มขึ้นมาสู้กล้อง
                        clahe = cv2.createCLAHE(clipLimit=4.0, tileGridSize=(8, 8))
                        enhanced = clahe.apply(divided)

                        # เหลาขอบตัวเลขให้คมชัด
                        kernel = np.array([[0, -0.5, 0], [-0.5, 3, -0.5], [0, -0.5, 0]])
                        sharpened = cv2.filter2D(enhanced, -1, kernel)

                        return cv2.cvtColor(sharpened, cv2.COLOR_GRAY2BGR)

                    # หั่นโซนมุมขวาบน (เลขที่, เล่ม, หน้า)
                    z1_img = img_cv[
                        0 : int(img_h * 0.42), int(img_w * 0.43) : img_w
                    ].copy()
                    z1_img = enhance_handwriting(z1_img)

                    # หั่นโซนมุมซ้ายบน (ตำแหน่งที่ดิน)
                    z2_img = img_cv[0 : int(img_h * 0.42), 0 : int(img_w * 0.57)].copy()
                    z2_img = enhance_handwriting(z2_img)

                    top_half_img = img_cv[0 : int(img_h * 0.70), 0:img_w].copy()

                    pil_z1 = Image.fromarray(cv2.cvtColor(z1_img, cv2.COLOR_BGR2RGB))
                    pil_z2 = Image.fromarray(cv2.cvtColor(z2_img, cv2.COLOR_BGR2RGB))
                    pil_top = Image.fromarray(
                        cv2.cvtColor(top_half_img, cv2.COLOR_BGR2RGB)
                    )

                    thai_numeral_guide = """
                    🚨 THAI NUMERAL OCR MASTER RULESET (STRICT MODE)

                    เป้าหมาย:
                    แปลงเลขไทยเป็นเลขอารบิกโดยอาศัยรูปร่างจริงในภาพเท่านั้น
                    ห้ามเดา
                    ห้ามเติม
                    ห้ามใช้บริบทช่วยเดา

                    ━━━━━━━━━━━━━━━━━━

                    ๐ → 0

                    ลักษณะ:
                    - วงกลมปิด
                    - ไม่มีหาง
                    - ไม่มีรอยหยัก
                    - ไม่มีส่วนยื่นขึ้น

                    หากมีหางขึ้นด้านบนแม้เพียงเล็กน้อย
                    ห้ามตีความเป็น ๐

                    ━━━━━━━━━━━━━━━━━━

                    ๑ → 1

                    ลักษณะ:
                    - ม้วนอยู่ล่าง
                    - ไม่มีหัวหยัก
                    - ไม่มีหางยาวตั้งขึ้น

                    จุดเด่น:
                    ม้วนล่างชัดเจน

                    ห้ามสับสนกับ:
                    ๗
                    ๙

                    ━━━━━━━━━━━━━━━━━━

                    ๒ → 2

                    ลักษณะ:
                    - หัวหยัก
                    - หางตวัดขึ้น

                    จุดเด่น:
                    มีหัวหยัก + หางขึ้น

                    ห้ามสับสนกับ:
                    ๗
                    ๓

                    ━━━━━━━━━━━━━━━━━━

                    ๓ → 3

                    ลักษณะ:
                    - ส่วนบนคล้าย W คว่ำ
                    - มีสองยอด

                    จุดเด่น:
                    หัวสองยอด

                    ห้ามสับสนกับ:
                    ๘

                    ━━━━━━━━━━━━━━━━━━

                    ๔ → 4

                    ลักษณะ:
                    - เส้นบนโค้งเรียบ
                    - ไม่มีวงกลมเล็กที่ปลาย

                    กฎเด็ดขาด:
                    ถ้าไม่พบวงกลมปลายบน
                    ห้ามตอบ ๕

                    ━━━━━━━━━━━━━━━━━━

                    ๕ → 5

                    ลักษณะ:
                    - มีวงกลมเล็กที่ปลายบน

                    กฎเด็ดขาด:
                    ถ้าพบวงกลมเล็กปลายบน
                    ให้เลือก ๕ ก่อนเสมอ

                    ━━━━━━━━━━━━━━━━━━

                    ๖ → 6

                    ลักษณะ:
                    - ตะขอโค้งซ้าย
                    - เปิดด้านบน

                    ห้ามสับสนกับ:
                    ๐
                    ๙

                    ━━━━━━━━━━━━━━━━━━

                    ๗ → 7

                    ลักษณะ:
                    - หัวหยัก
                    - หางยาวพุ่งขึ้น

                    จุดเด่น:
                    สูงและชะลูด

                    ━━━━━━━━━━━━━━━━━━

                    ๘ → 8

                    ลักษณะ:
                    - มีหยักแหลมบนหัว
                    - คล้ายไม้ไต่คู้

                    จุดเด่น:
                    ยอดแหลมด้านบน

                    ━━━━━━━━━━━━━━━━━━

                    ๙ → 9

                    ลักษณะ:
                    - ม้วนกลมล่างซ้าย
                    - หางยาวขึ้นบน

                    จุดเด่น:
                    ม้วนล่าง + หางบน

                    ━━━━━━━━━━━━━━━━━━

                    CONFUSION PAIRS

                    4 vs 5
                    - มีวงกลมปลายบน = 5
                    - ไม่มีวงกลมปลายบน = 4

                    1 vs 9
                    - มีหางขึ้นบน = 9
                    - ไม่มีหางขึ้นบน = 1

                    2 vs 7
                    - หางยาวตรงขึ้น = 7
                    - หางตวัด = 2

                    3 vs 8
                    - หัวสองยอด = 3
                    - ยอดแหลมเดียว = 8

                    0 vs 6
                    - วงปิด = 0
                    - ตะขอเปิด = 6

                    ━━━━━━━━━━━━━━━━━━

                    VALIDATION PROCESS

                    ก่อนตอบเลขทุกตัว

                    STEP 1:
                    ตรวจรูปร่าง

                    STEP 2:
                    เทียบคู่สับสน

                    STEP 3:
                    ตรวจซ้ำอีกครั้ง

                    STEP 4:
                    ค่อยแปลงเป็นเลขอารบิก

                    ━━━━━━━━━━━━━━━━━━

                    CONFIDENCE RULE

                    ถ้ามั่นใจต่ำกว่า 95%

                    ตอบ "-"

                    ห้ามเดา

                    ห้ามประมาณ

                    ห้ามใช้บริบทเดา

                    ห้ามเติมตัวเลขที่มองไม่เห็น

                    ━━━━━━━━━━━━━━━━━━

                    สำหรับเลขโฉนด

                    ให้อ่านทีละตัวจากซ้ายไปขวา

                    เช่น

                    ๓๕๘๑๗

                    ต้องตรวจ

                    3 → 5 → 8 → 1 → 7

                    ทีละตัว

                    ห้ามดูเป็นกลุ่ม

                    ━━━━━━━━━━━━━━━━━━

                    กฎสูงสุด

                    มองเห็นไม่ชัด = "-"

                    ไม่แน่ใจ = "-"

                    อ่านไม่ได้ = "-"

                    ห้ามเดาเด็ดขาด
                    """

                    # 🚨 3. เพิ่ม "กฎเหล็กกัน AI หลอน (Anti-Hallucination)" ตรงนี้!
                    anti_hallucination_rule = (
                        "🚨 กฎเหล็กขั้นสูงสุด (Strict Rules - Anti-Hallucination):\n"
                        "1. ห้ามเดาข้อมูล หรือเติมคำเองเด็ดขาด! ให้อ่านเฉพาะตัวอักษรที่ปรากฏในภาพเท่านั้น\n"
                        "2. หากลายมือตวัดจนอ่านไม่ออก เลือนลาง หรือไม่แน่ใจ ให้ตอบเป็นเครื่องหมาย '-' (ขีดแดช) ทันที ห้ามมั่วชื่ออำเภอ/จังหวัดขึ้นมาเอง\n"
                        "3. ข้อมูลตำแหน่งที่ดิน (ตำบล อำเภอ จังหวัด) ต้องสัมพันธ์กันตามที่เขียนจริงในเอกสารเท่านั้น\n"
                        "4. สำคัญมาก: หากตัวเลขมีแถบสีเทา, รอยขีดฆ่า, หรือตรายางปั๊มทับอยู่ ให้คุณพยายาม 'เพ่ง' และวิเคราะห์เส้นโครงสร้างของตัวเลขที่ซ่อนอยู่ข้างใต้ให้ดีที่สุด ห้ามข้ามเว้นแต่จะมองไม่เห็นเส้นเลยจริงๆ\n"
                    )

                    if "น.ส.4" in selected_type:
                        prompt_contents = [
                            "นี่คือภาพโฉนดที่ดิน น.ส.4 จ. (ครุฑแดง) ของประเทศไทย:",
                            # 🚀 เปลี่ยนคำอธิบายโพย: สั่งห้ามเอาไปใช้กับตัวเลข!
                            "💡 ข้อมูลตัวช่วย (OCR Cheat Sheet): ใช้สำหรับดูชื่อ อำเภอ ตำบล และระวางเท่านั้น ห้ามนำตัวเลขในนี้ไปใช้กับช่อง 'เลขที่, เล่ม, หน้า' เด็ดขาด:",
                            f"--- เริ่มข้อความดิบ ---\n{raw_text}\n--- จบข้อความดิบ ---",
                            thai_numeral_guide,
                            anti_hallucination_rule,
                            "🔍 รูปที่ 1: ภาพซูมมุมขวาบน (ลายมือเขียนใต้เทปกาว - บังคับให้อ่าน เลขที่, เล่ม, หน้า จากรูปนี้ด้วยตาของคุณเองเท่านั้น ห้ามใช้โพยเด็ดขาด):",
                            pil_z1,
                            "🔍 รูปที่ 2: ภาพซูมมุมซ้ายบน (ให้อ่าน ตำแหน่งที่ดิน จากรูปนี้):",
                            pil_z2,
                            "📄 รูปที่ 3: ภาพกว้างครึ่งบน (สำหรับดูเนื้อที่ และบริบทอื่นๆ):",
                            pil_top,
                            """
                            หน้าที่ของคุณ:
                            1. ตรวจสอบก่อนว่ารูปนี้คือ "ด้านหลัง" (ตารางสารบัญจดทะเบียน) หรือไม่ (ถ้าใช่ ตอบ JSON "error": "is_back_side")
                            2. หากตรวจสอบแล้วว่าประเภทถูกต้อง ให้อ่านข้อมูลตามปกติ
                            
                            🚨 กฎเหล็กขั้นเด็ดขาด (Anti-Cheat): 
                            - สำหรับช่อง "เลขที่", "เล่ม", "หน้า", "เลขที่ดิน" และ "หน้าสำรวจ" ที่เป็น 'ลายมือเขียน' บังคับให้คุณอ่านจาก **รูปที่ 1 และ 2 เท่านั้น** ห้ามแอบดึงตัวเลขจาก OCR Cheat Sheet มาตอบเด็ดขาด (เพราะในนั้นคือเลขรหัสพิมพ์โรงงาน ไม่ใช่เลขโฉนด!)
                            - บังคับให้พิมพ์ "ตัวเลขไทย" ที่คุณเพ่งเห็นจากภาพลงในฟิลด์ _thai_ ก่อนทำการแปลงเป็นอารบิก
                            - ทริค: เลข 8 ไทย (๘) ใต้เทปจะมีรอยหยักแหลมชี้ขึ้นด้านบน ให้สังเกตดีๆ
                            
                            ตอบเป็น JSON รูปแบบนี้เท่านั้น ห้ามมีข้อความอื่น:
                            {
                                "error": "",
                                "_thai_deed_no": "ตัวเลขไทยตรง 'เลขที่'",
                                "deed_no": "อารบิก",
                                "_thai_vol": "ตัวเลขไทยตรง 'เล่ม'",
                                "deed_vol": "อารบิก",
                                "_thai_page": "ตัวเลขไทยตรง 'หน้า'",
                                "deed_page": "อารบิก",
                                "district": "อำเภอ",
                                "province": "จังหวัด",
                                "loc_rawang": "ระวาง",
                                "_thai_land_no": "ตัวเลขไทยตรง 'เลขที่ดิน'",
                                "loc_land_no": "อารบิก",
                                "_thai_survey": "ตัวเลขไทยตรง 'หน้าสำรวจ'",
                                "loc_survey": "อารบิก",
                                "loc_subdist": "ตำบล",
                                "front_area": "เนื้อที่ (  ไร่  งาน  ตร.ว.)"
                            }
                            """,
                        ]
                    elif "น.ส.3 ก." in selected_type:
                        prompt_contents = [
                            "นี่คือภาพหนังสือรับรองการทำประโยชน์ น.ส.3 ก. (ครุฑเขียว) ของประเทศไทย:",
                            thai_numeral_guide,
                            anti_hallucination_rule,
                            "🔍 รูปที่ 1: ภาพซูมมุมขวาบน (ปรับแต่งลอกแถบเทปออกแล้ว ให้อ่าน เลขที่, เล่ม, หน้า จากรูปนี้เป็นหลัก):",
                            pil_z1,
                            "🔍 รูปที่ 2: ภาพซูมมุมซ้ายบน (ให้อ่าน ตำแหน่งที่ดิน จากรูปนี้):",
                            pil_z2,
                            "📄 รูปที่ 3: ภาพกว้างครึ่งบน (สำหรับดูเนื้อที่ และบริบทอื่นๆ):",
                            pil_top,
                            """
                            หน้าที่ของคุณ:
                            1. ตรวจสอบก่อนว่ารูปนี้คือ "ด้านหลัง" (ตารางสารบัญจดทะเบียน) หรือไม่
                            - หากพบคำว่า "สารบัญจดทะเบียน" หรือเป็นตารางจดทะเบียนด้านหลัง ให้ตอบ JSON แค่ฟิลด์ "error" ว่า "is_back_side" แล้วจบการทำงานทันที
                            2. หากไม่ใช่ด้านหลัง ให้ตรวจสอบว่านี่คือ "น.ส.3 ก." (ครุฑเขียว) จริงหรือไม่
                            - หากพบคำว่า "โฉนดที่ดิน" หรือพบว่าเป็น "น.ส.4 จ." (ครุฑแดง) หรือ "น.ส.3" (ครุฑดำ) ให้ตอบ JSON แค่ฟิลด์ "error" ว่า "wrong_deed_type" แล้วจบการทำงานทันที
                            3. หากตรวจสอบแล้วว่าประเภทถูกต้อง ให้อ่านข้อมูลตามปกติ
                            
                            ตอบเป็น JSON รูปแบบนี้เท่านั้น ห้ามมีข้อความอื่น:
                            {
                                "error": "ใส่ค่าว่าง ถ้าถูกต้อง, ใส่ 'is_back_side' ถ้าเป็นด้านหลัง, หรือ 'wrong_deed_type' ถ้าประเภทไม่ตรง",
                                "_analysis_deed_no": "วิเคราะห์ทีละหลัก...",
                                "_analysis_vol": "วิเคราะห์ทีละหลัก...",
                                "deed_no": "เลขที่",
                                "deed_vol": "เล่ม",
                                "deed_page": "หน้า",
                                "district": "อำเภอ",
                                "province": "จังหวัด",
                                "loc_rawang": "ระวางรูปถ่ายทางอากาศชื่อ",
                                "loc_land_no": "เลขที่ดิน",
                                "owner_house": "หมายเลข",
                                "loc_survey": "แผ่นที่",
                                "loc_subdist": "ตำบล",
                                "front_area": "เนื้อที่ (  ไร่  งาน  ตร.ว.)"
                            }
                            """,
                        ]
                    else:  # น.ส.3 (ครุฑดำ)
                        prompt_contents = [
                            "นี่คือภาพหนังสือรับรองการทำประโยชน์ น.ส.3 (ครุฑดำ) ของประเทศไทย:",
                            thai_numeral_guide,
                            anti_hallucination_rule,
                            "🔍 รูปที่ 1: ภาพซูมมุมขวาบน (ปรับแต่งลอกแถบเทปออกแล้ว ให้อ่าน เล่ม, หน้า, เลขที่ จากรูปนี้เป็นหลัก):",
                            pil_z1,
                            "🔍 รูปที่ 2: ภาพซูมมุมซ้ายบน (ให้อ่าน หมู่ที่, ตำบล จากรูปนี้):",
                            pil_z2,
                            "📄 รูปที่ 3: ภาพกว้างครึ่งบน (สำหรับดูเนื้อที่ และบริบทอื่นๆ):",
                            pil_top,
                            """
                            หน้าที่ของคุณ:
                            1. ตรวจสอบก่อนว่ารูปนี้คือ "ด้านหลัง" (ตารางสารบัญจดทะเบียน) หรือไม่
                            - หากพบคำว่า "สารบัญจดทะเบียน" หรือเป็นตารางจดทะเบียนด้านหลัง ให้ตอบ JSON แค่ฟิลด์ "error" ว่า "is_back_side" แล้วจบการทำงานทันที
                            2. หากไม่ใช่ด้านหลัง ให้ตรวจสอบว่านี่คือ "น.ส.3" (ครุฑดำ) จริงหรือไม่
                            - หากพบคำว่า "โฉนดที่ดิน" หรือพบว่าเป็น "น.ส.4 จ." (ครุฑแดง) หรือ "น.ส.3 ก." (ครุฑเขียว) ให้ตอบ JSON แค่ฟิลด์ "error" ว่า "wrong_deed_type" แล้วจบการทำงานทันที
                            3. หากตรวจสอบแล้วว่าประเภทถูกต้อง ให้อ่านข้อมูลตามปกติ
                            
                            ตอบเป็น JSON รูปแบบนี้เท่านั้น ห้ามมีข้อความอื่น:
                            {
                                "error": "ใส่ค่าว่าง ถ้าถูกต้อง, ใส่ 'is_back_side' ถ้าเป็นด้านหลัง, หรือ 'wrong_deed_type' ถ้าประเภทไม่ตรง",
                                "_analysis_deed_no": "วิเคราะห์ทีละหลัก...",
                                "_analysis_vol": "วิเคราะห์ทีละหลัก...",
                                "deed_no": "เลขที่",
                                "deed_vol": "เล่ม",
                                "deed_page": "หน้า",
                                "district": "อำเภอ",
                                "province": "จังหวัด",
                                "owner_moo": "หมู่ที่",
                                "loc_subdist": "ตำบล",
                                "front_area": "เนื้อที่ (  ไร่  งาน  ตร.ว.)"
                            }
                            """,
                        ]

                # 🟢 แทรกโค้ดนี้เข้าไปต่อท้ายบล็อกด้านบนครับ
                elif side == "back":
                    img_h, img_w = img_cv.shape[:2]

                    # 1. ภาพเต็มตาราง (ใช้ภาพที่ปรับแสงแล้ว)
                    enhanced_color = self.enhance_lighting(img_cv)
                    pil_back = Image.fromarray(
                        cv2.cvtColor(enhanced_color, cv2.COLOR_BGR2RGB)
                    )

                    # 2. หั่นแนวตั้งคอลัมน์ขวาสุด (สำหรับอ่านชื่อเจ้าพนักงาน)
                    x_start = int(img_w * 0.60)
                    zoomed_officer_img = enhanced_color[:, x_start:img_w]

                    # 3. ซูมแค่ 1.5 เท่า ป้องกันภาพแตกจน AI เดาชื่อแปลกๆ
                    zoomed_zoomed = cv2.resize(
                        zoomed_officer_img,
                        None,
                        fx=1.5,
                        fy=1.5,
                        interpolation=cv2.INTER_CUBIC,
                    )
                    pil_zoomed = Image.fromarray(
                        cv2.cvtColor(zoomed_zoomed, cv2.COLOR_BGR2RGB)
                    )

                    # 🟢 ✨ Prompt สั่งห้ามเดา + แก้บั๊ก "ครุฑในตรายาง"
                    prompt_contents = [
                        "นี่คือข้อมูลสารบัญจดทะเบียน (ด้านหลังโฉนด):",
                        "📄 รูปที่ 1 (ภาพเต็มตาราง):",
                        pil_back,
                        "🔍 รูปที่ 2 (ภาพคอลัมน์ 'เจ้าพนักงาน' ขวาสุด):",
                        pil_zoomed,
                        """
                        หน้าที่ของคุณ: 
                        1. ตรวจสอบก่อนว่านี่คือ "ด้านหลัง" (ตารางสารบัญจดทะเบียน) จริงหรือไม่
                           - ด้านหลังจะมี "ตาราง" และอาจมี "ตรายางวงกลมสีแดง" ประทับอยู่ (ห้ามสับสนกับครุฑด้านหน้าเด็ดขาด)
                           - หากภาพเป็นรูปแผนที่แปลงที่ดินขนาดใหญ่ ถึงจะตอบ JSON "error": "is_front_side" แล้วจบการทำงาน
                           
                        2. ให้อ่านข้อมูลตารางบรรทัดล่าสุด (บรรทัดล่างสุดที่มีข้อมูลเขียนอยู่)
                        
                        🚨 กฎเหล็กขั้นเด็ดขาด (STRICT NO-HALLUCINATION):
                        - ห้ามแต่งชื่อ หรือนามสกุลขึ้นมาเองเด็ดขาด
                        - ให้อ่านเฉพาะข้อความ "สีน้ำเงิน หรือ สีดำ" ในวงเล็บจากรูปที่ 2 มองข้ามรอยตรายางสีแดงไปเลย
                        - ต้องมีคำนำหน้าชื่อด้วยเสมอ (นาง, นางสาว, นาย)
                        - หากภาพเลือนลางจนไม่แน่ใจ หรืออ่านชื่อไม่ได้ ให้ตอบ "-" (ขีดแดช) ทันที ห้ามเดาคำศัพท์
                        - ช่องไหนที่มองไม่เห็นข้อมูล ให้ตอบ "-" (ขีดแดช) เสมอ
                        
                        ตอบเป็น JSON รูปแบบนี้เท่านั้น ห้ามมีข้อความอื่น:
                        {
                            "error": "",
                            "back_date": "วัน เดือน ปี ที่จดทะเบียน",
                            "back_type": "ประเภทการจดทะเบียน",
                            "back_grantor": "ผู้ให้สัญญา (ถ้าเป็นช่องว่างให้ตอบ '-')",
                            "back_grantee": "ผู้รับสัญญา (ถ้าเป็นช่องว่างให้ตอบ '-')",
                            "back_area": "เนื้อที่ดินตามสัญญา (ถ้าเป็นช่องว่างให้ตอบ '-')",
                            "back_remain": "เนื้อที่ดินคงเหลือ (ถ้าเป็นช่องว่างให้ตอบ '-')",
                            "back_new_deed": "ระวาง/โฉนดที่ดินใหม่ (ถ้าเป็นช่องว่างให้ตอบ '-')",
                            "back_officer": "ชื่อเจ้าพนักงานที่ดินในวงเล็บ (ต้องมีคำนำหน้าชื่อด้วย ห้ามเดา ถ้ารูปเบลอให้อ่านไม่ได้ให้ตอบ '-')"
                        }
                        """,
                    ]

                try:
                    max_retries = 3  # ให้ลองตื๊อสูงสุด 4 ครั้ง
                    retry_delay = 15  # เริ่มต้นให้รอ 5 วินาที
                    response = None

                    for attempt in range(max_retries):
                        try:
                            # อัปเดตข้อความบนปุ่มให้รู้ว่ากำลังพยายามรอบที่เท่าไหร่
                            self.btn_ocr.configure(
                                text=f"⏳ พยายามเชื่อมต่อรอบที่ {attempt + 1}/{max_retries}..."
                            )
                            self.root.update()

                            response = gemini_client.models.generate_content(
                                model="gemini-flash-lite-latest",  # ใช้โมเดลตัวเบาสุด
                                contents=prompt_contents,
                                config={
                                    "temperature": 0.0,
                                    "response_mime_type": "application/json",
                                },
                            )
                            break  # ถ้าทำงานสำเร็จ (ไม่ Error) ให้เบรกออกจากลูปเลย!

                        except Exception as api_err:
                            error_msg = str(api_err)

                            # ✨ เพิ่มบรรทัดนี้ลงไป เพื่อแอบดูว่ากูเกิลด่าว่าอะไร!
                            print(f"\n🚨 [DEBUG] ข้อความจาก Google: {error_msg}\n")

                            # ถ้าเจอ Error 503 (เซิร์ฟเวอร์เต็ม) หรือ 429 (โควต้าเต็ม)
                            if "503" in error_msg or "429" in error_msg:
                                if attempt < max_retries - 1:
                                    print(
                                        f"⚠️ เซิร์ฟเวอร์ไม่ว่าง (รอบที่ {attempt + 1}) กำลังรอ {retry_delay} วินาทีแล้วลองใหม่..."
                                    )
                                    time.sleep(retry_delay)
                                    retry_delay += 15  # ถ้ารอบหน้ายังไม่ได้อีก ให้รอนานขึ้นเป็น 8 วินาที, 11 วินาที
                                    continue
                                else:
                                    raise Exception(
                                        f"เซิร์ฟเวอร์ปลายทางขัดข้องจริงๆ ลองตื๊อไป {max_retries} รอบแล้วก็ยังล่มครับ 😭"
                                    )
                            else:
                                raise api_err  # ถ้าเป็น Error เรื่องอื่น ให้โยน Error ออกไปตามปกติ

                    # ถ้าผ่านลูปมาได้แต่ response ยังเป็น None แปลว่าพังยับ
                    if not response:
                        raise Exception("ไม่ได้รับการตอบกลับจากเซิร์ฟเวอร์")
                    # ---------------------------------------------------------
                    raw_text_json = response.text

                    json_match = re.search(r"\{.*\}", raw_text_json, re.DOTALL)
                    clean_json_str = (
                        json_match.group(0)
                        if json_match
                        else raw_text_json.strip()
                        .removeprefix("```json")
                        .removesuffix("```")
                        .strip()
                    )
                    data = json.loads(clean_json_str)

                    numeric_fields = [
                        "deed_no",
                        "deed_vol",
                        "deed_page",
                        "land_no",
                        "survey_page",
                        "loc_land_no",
                        "loc_survey",
                        "owner_house",
                        "owner_moo",
                    ]

                    for field in numeric_fields:

                        if field in data:
                            data[field] = fix_ocr_number(data[field])

                    # =======================================================
                    # 🟢 ✨ ดักจับกรณีสแกนผิดหน้า (หน้า/หลัง ไม่ตรงกับตัวเลือก)
                    # =======================================================
                    if data.get("error") == "is_back_side":
                        messagebox.showerror(
                            "สแกนผิดด้าน!",
                            "ระบบตรวจพบว่ารูปภาพที่คุณอัปโหลดคือ 'ด้านหลัง' (สารบัญจดทะเบียน)\n\nกรุณาเปลี่ยนตัวเลือกเป็น '🔄 สแกนด้านหลัง (สารบัญจดทะเบียน)' ก่อนกดสแกนครับ/ค่ะ",
                        )
                        self.clear_data(keep_image=True)
                        self.btn_ocr.configure(
                            text="🚀 ประมวลผลข้อมูล (Run OCR)", state="normal"
                        )
                        return

                    if data.get("error") == "is_front_side":
                        messagebox.showerror(
                            "สแกนผิดด้าน!",
                            "ระบบตรวจพบว่ารูปภาพที่คุณอัปโหลดคือ 'ด้านหน้า' ข้อมูลโฉนด\n\nกรุณาเปลี่ยนตัวเลือกเป็น '📄 สแกนด้านหน้า (ข้อมูลโฉนด)' ก่อนกดสแกนครับ/ค่ะ",
                        )
                        self.clear_data(keep_image=True)
                        self.btn_ocr.configure(
                            text="🚀 ประมวลผลข้อมูล (Run OCR)", state="normal"
                        )
                        return

                    # =======================================================
                    # 🟢 ✨ ดักจับกรณีผู้ใช้เลือกโหมดโฉนด ไม่ตรงกับรูปภาพ (จุดที่ 2)
                    # =======================================================
                    if data.get("error") == "wrong_deed_type":
                        messagebox.showerror(
                            "ประเภทโฉนดไม่ตรงกัน!",
                            f"ระบบตรวจพบว่ารูปภาพที่คุณอัปโหลด ไม่ใช่โฉนดประเภท '{selected_type}'\n\nกรุณาเปลี่ยนตัวเลือกประเภทโฉนดให้ถูกต้อง ก่อนกดสแกนครับ/ค่ะ",
                        )
                        self.clear_data(keep_image=True)
                        self.btn_ocr.configure(
                            text="🚀 ประมวลผลข้อมูล (Run OCR)", state="normal"
                        )
                        return
                    # =======================================================

                    if data.get("error") == "wrong_document":
                        messagebox.showerror(
                            "แจ้งเตือนการใช้งาน",
                            "ระบบตรวจพบภาพใบหน้า หรือรูปแบบของ 'บัตรประจำตัวประชาชน'\n\nกรุณาเปลี่ยนประเภทเอกสารเป็น 'สแกนบัตรประชาชน' ครับ/ค่ะ",
                        )
                        self.clear_data(keep_image=True)
                        self.btn_ocr.configure(
                            text="🚀 ประมวลผลข้อมูล (Run OCR)", state="normal"
                        )
                        return

                    # 🚨 ✨ ด่านตรวจสำเนาโฉนด (ย้ายมาไว้ตรงนี้! ตรวจหลังจากมั่นใจแล้วว่าผู้ใช้ไม่ได้สแกนผิดหน้า)
                    if (
                        is_photocopy
                        and current_mode == "title_deed"
                        and side == "front"
                    ):
                        messagebox.showerror(
                            "แจ้งเตือนความปลอดภัย",
                            "ระบบตรวจพบว่าภาพดังกล่าวเป็น 'สำเนาโฉนดที่ดิน'\n\nเพื่อความปลอดภัย กรุณาใช้โฉนดฉบับจริง (ที่มีสี) ในการสแกนเท่านั้นครับ/ค่ะ",
                        )
                        self.clear_data(keep_image=True)
                        self.btn_ocr.configure(
                            text="🚀 ประมวลผลข้อมูล (Run OCR)", state="normal"
                        )
                        return

                    if side == "front":
                        # 1. หยอดข้อมูลพื้นฐานที่มีร่วมกันทุกโฉนด
                        self.ent_deed_no.insert(0, str(data.get("deed_no", "")))
                        self.ent_deed_vol.insert(0, str(data.get("deed_vol", "")))
                        self.ent_deed_page.insert(0, str(data.get("deed_page", "")))
                        self.ent_deed_district.insert(0, data.get("district", ""))
                        self.ent_deed_province.insert(0, data.get("province", ""))
                        self.ent_loc_subdist.insert(0, data.get("loc_subdist", ""))
                        self.ent_issue_area.insert(0, str(data.get("front_area", "")))

                        # 2. หยอดข้อมูลตามประเภทโฉนดที่เปิดอยู่บน GUI จริงๆ เท่านั้น (ป้องกันช่องซ่อนแล้ว Error)
                        if "น.ส.4" in selected_type:
                            self.ent_loc_rawang.insert(0, data.get("loc_rawang", ""))
                            self.ent_loc_land_no.insert(
                                0, str(data.get("loc_land_no", ""))
                            )
                            self.ent_loc_survey.insert(
                                0, str(data.get("loc_survey", ""))
                            )

                        elif "น.ส.3 ก." in selected_type:
                            self.ent_loc_rawang.insert(0, data.get("loc_rawang", ""))
                            self.ent_loc_land_no.insert(
                                0, str(data.get("loc_land_no", ""))
                            )
                            self.ent_loc_survey.insert(
                                0, str(data.get("loc_survey", ""))
                            )
                            # ช่องพิเศษของ น.ส.3 ก. (หมายเลข)
                            if hasattr(self, "ent_owner_house"):
                                self.ent_owner_house.delete(0, "end")
                                self.ent_owner_house.insert(
                                    0, str(data.get("owner_house", ""))
                                )

                        elif "น.ส.3 (ครุฑดำ)" in selected_type:
                            # ช่องพิเศษของ น.ส.3 (หมู่ที่)
                            if hasattr(self, "ent_owner_moo"):
                                self.ent_owner_moo.delete(0, "end")
                                self.ent_owner_moo.insert(
                                    0, str(data.get("owner_moo", ""))
                                )
                    # 🟢 แทรกโค้ดนี้เข้าไปต่อท้ายบล็อกด้านบนครับ
                    elif side == "back":
                        self.ent_back_date.insert(0, str(data.get("back_date", "")))
                        self.ent_back_type.insert(0, str(data.get("back_type", "")))
                        self.ent_back_grantor.insert(
                            0, str(data.get("back_grantor", ""))
                        )
                        self.ent_back_grantee.insert(
                            0, str(data.get("back_grantee", ""))
                        )
                        self.ent_back_area.insert(0, str(data.get("back_area", "")))
                        self.ent_back_remain.insert(0, str(data.get("back_remain", "")))
                        self.ent_back_new_deed.insert(
                            0, str(data.get("back_new_deed", ""))
                        )
                        self.ent_back_officer.insert(
                            0, str(data.get("back_officer", ""))
                        )

                    # 🟢 แทรกโค้ดนี้เพื่อสั่งให้โปรแกรม "จำ" รูปภาพแยกกระเป๋ากัน!
                    if side == "front":
                        self.front_image_cache = self.memory_image
                    elif side == "back":
                        self.back_image_cache = self.memory_image

                except Exception as e:
                    error_msg = str(e)
                    print(f"Data Extraction Error: {error_msg.encode('utf-8')}")

                    # ✨ อัปเดต: เพิ่มการเช็ก 503 และ High demand เข้าไปด้วย
                    if (
                        "429" in error_msg
                        or "503" in error_msg
                        or "UNAVAILABLE" in error_msg
                        or "RESOURCE_EXHAUSTED" in error_msg
                        or "quota" in error_msg.lower()
                        or "high demand" in error_msg.lower()
                    ):
                        messagebox.showwarning(
                            "ระบบขัดข้องชั่วคราว",
                            "ขณะนี้เซิร์ฟเวอร์มีผู้ใช้งานจำนวนมาก/โควต้า API เต็มชั่วคราว\n\nกรุณารอสักครู่ (ประมาณ 1 นาที) แล้วกดรันประมวลผลใหม่อีกครั้งครับ/ค่ะ",
                        )
                    else:
                        messagebox.showwarning(
                            "แจ้งเตือนการประมวลผล",
                            "ระบบไม่สามารถดึงข้อมูลจากเอกสารได้ครบถ้วน\n\nกรุณาตรวจสอบความคมชัดของรูปภาพ หรือจัดหน้าเอกสารให้อยู่ในกรอบ แล้วลองใหม่อีกครั้ง",
                        )

            # 🔄 7. จัดการข้อมูลบัตรประชาชน (แบบ Spatial Order + Regex)
            # ========================================================
            if current_mode == "id_card":
                if id_match := re.search(
                    r"\b\d\s?-?\s?\d{4}\s?-?\s?\d{5}\s?-?\s?\d{2}\s?-?\s?\d\b", raw_text
                ):
                    d = re.sub(r"\D", "", id_match.group())
                    self.ent_id.insert(
                        0, f"{d[0]}-{d[1:5]}-{d[5:10]}-{d[10:12]}-{d[12]}"
                    )

                if name_th := re.search(
                    r"(นางสาว|น\.ส\.|นาย|นาง|ด\.ช\.|ด\.ญ\.)\s*([ก-๙]+)\s+([ก-๙\s]+)",
                    raw_text,
                ):
                    self.ent_prefix_th.insert(0, name_th.group(1))
                    self.ent_name_th.insert(0, name_th.group(2))
                    self.ent_lastname_th.insert(
                        0, name_th.group(3).split("\n")[0].strip()
                    )

                if name_en := re.search(
                    r"(?:Name|How|Row|Kow|Nam)\s+(Mr\.|Mrs\.|Miss|Ms\.|Master)?\s*([A-Za-z]+(?:\s+[A-Za-z]+)*?)(?=\n|Last|$)",
                    raw_text,
                    re.IGNORECASE,
                ):
                    if name_en.group(1):
                        self.ent_prefix_en.insert(0, name_en.group(1).strip())
                    self.ent_name_en.insert(0, name_en.group(2).strip())

                if lname_en := re.search(
                    r"Last\s*\w*\s+([A-Za-z][A-Za-z\s\-]+?)(?=\n|$|\d)",
                    raw_text,
                    re.IGNORECASE,
                ):
                    self.ent_lastname_en.insert(
                        0, lname_en.group(1).split("\n")[0].strip()
                    )

                if religion_match := re.search(r"ศาสนา\s*([ก-๙A-Za-z]+)", raw_text):
                    self.ent_religion.insert(0, religion_match.group(1).strip())
                elif religion_match := re.search(
                    r"(อิสลาม|พุทธ|คริสต์|ฮินดู|ซิกข์)", raw_text
                ):
                    self.ent_religion.insert(0, religion_match.group(1).strip())

                text_clean_id = re.sub(r"\s+", " ", raw_text)
                is_lifetime = "ตลอดชีพ" in text_clean_id

                date_pattern = (
                    r"(\d{1,2})[\s_]*([ก-๙]{1,2}\.?\s*[ก-๙]{0,2}\.?)[\s_]*(25\d{2})"
                )
                extracted_dates = []
                seen_years = set()

                for m in re.finditer(date_pattern, raw_text):
                    d = m.group(1).strip()
                    mo = re.sub(r"[^ก-๙\.]", "", m.group(2)).strip()
                    y = m.group(3).strip()
                    if y not in seen_years:
                        seen_years.add(y)
                        date_str = f"{d} {mo} {y}"
                        extracted_dates.append(date_str)

                self.ent_dob.delete(0, "end")
                self.ent_issue.delete(0, "end")
                self.ent_expiry.delete(0, "end")

                if len(extracted_dates) >= 3:
                    self.ent_dob.insert(0, extracted_dates[0])

                    # ✨ บังคับแก้ AI ตาฝาดเฉพาะ "วันที่ออกบัตร"
                    issue_date = extracted_dates[1]
                    # ถ้า AI อ่านเป็น 258x หรือ 259x ให้บังคับเปลี่ยนเป็น 256x และ 255x ทันที
                    issue_date = re.sub(r"258(\d)", r"256\1", issue_date)
                    issue_date = re.sub(r"259(\d)", r"255\1", issue_date)

                    self.ent_issue.insert(0, issue_date)
                    self.ent_expiry.insert(0, extracted_dates[2])

                elif len(extracted_dates) == 2:
                    self.ent_dob.insert(0, extracted_dates[0])
                    if is_lifetime:
                        issue_date = extracted_dates[1]
                        issue_date = re.sub(r"258(\d)", r"256\1", issue_date)
                        issue_date = re.sub(r"259(\d)", r"255\1", issue_date)
                        self.ent_issue.insert(0, issue_date)
                        self.ent_expiry.insert(0, "ตลอดชีพ")
                    else:
                        self.ent_expiry.insert(0, extracted_dates[1])

                elif len(extracted_dates) == 1:
                    self.ent_dob.insert(0, extracted_dates[0])

                # ... (อยู่ในส่วน if current_mode == "id_card" ของฟังก์ชัน do_ocr)

                if not self.ent_id.get():
                    # 💡 แทนที่จะโชว์แจ้งเตือนทันที ให้ลองทำภาพ Threshold เพิ่มเติมอีกรอบ
                    gray_img = cv2.cvtColor(original_img_cv, cv2.COLOR_BGR2GRAY)
                    _, thresh_img = cv2.threshold(
                        gray_img, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU
                    )

                    # ลองสแกน OCR ใหม่อีกรอบจากภาพที่ปรับ Threshold แล้ว
                    image_vision_retry = vision.Image(
                        content=cv2.imencode(".jpg", thresh_img)[1].tobytes()
                    )
                    response_retry = self.client.document_text_detection(
                        image=image_vision_retry
                    )
                    raw_text_retry = (
                        response_retry.text_annotations[0].description
                        if response_retry.text_annotations
                        else ""
                    )

                    # ลองค้นหาอีกรอบ
                    if id_match := re.search(
                        r"\b\d\s?-?\s?\d{4}\s?-?\s?\d{5}\s?-?\s?\d{2}\s?-?\s?\d\b",
                        raw_text_retry,
                    ):
                        d = re.sub(r"\D", "", id_match.group())
                        self.ent_id.insert(
                            0, f"{d[0]}-{d[1:5]}-{d[5:10]}-{d[10:12]}-{d[12]}"
                        )
                    else:
                        # 🟢 เปลี่ยนข้อความแจ้งเตือนตรงจุดนี้ครับ
                        messagebox.showwarning(
                            "แจ้งเตือนคุณภาพรูปภาพ",
                            "ภาพไม่ชัดเจนหรือเบลอ ทำให้ระบบไม่สามารถอ่านเลขประจำตัวประชาชนได้\n\nรบกวนถ่ายรูปหรืออัปโหลดภาพใหม่อีกครั้งครับ/ค่ะ",
                        )

                # ✨ แก้ให้กวาดทุกข้อความหลังคำว่า "ที่อยู่" ไปจนถึงบรรทัดของ "วันออกบัตร"
                addr_match = re.search(
                    r"ที่อยู่\s*(.*?)(?=\n\d{1,2}\s|วันออกบัตร|Date of Issue|Date of Expiry)",
                    raw_text,
                    re.DOTALL | re.IGNORECASE,
                )
                if addr_match:
                    full_addr = re.sub(
                        r"[A-Za-z0-9]+\s+[A-Za-z]+\.?\s+\d{4}|[A-Za-z]+|ไม่ใช้บัตรประจำตัว.*",
                        "",
                        addr_match.group(1),
                    )
                    full_addr = re.sub(r"\s+", " ", full_addr).strip()

                    # ✨ หั่น ตำบล อำเภอ จังหวัด (รองรับตัวย่อ ต. อ. จ.)
                    subdist_match = re.search(r"(ตำบล|แขวง|ต\.)\s*([^\s]+)", full_addr)
                    district_match = re.search(r"(อำเภอ|เขต|อ\.)\s*([^\s]+)", full_addr)
                    province_match = re.search(r"(จังหวัด|จ\.)\s*([^\s]+)", full_addr)

                    if subdist_match:
                        self.ent_subdist.insert(0, subdist_match.group(2))
                    if district_match:
                        self.ent_district.insert(0, district_match.group(2))
                    if province_match:
                        self.ent_province.insert(0, province_match.group(2))

                    # ตัดส่วน ตำบล อำเภอ จังหวัด ออก เหลือแค่ บ้านเลขที่ หมู่ ซอย
                    main_addr = re.sub(
                        r"(ตำบล|แขวง|ต\.|อำเภอ|เขต|อ\.|จังหวัด|จ\.).*", "", full_addr
                    ).strip()
                    self.txt_address.insert("end", main_addr)

        except Exception as e:
            messagebox.showerror("Error", f"เกิดข้อผิดพลาด:\n{str(e)}")
        finally:
            self.btn_ocr.configure(text="🚀 ประมวลผลข้อมูล (Run OCR)", state="normal")

    # ✨ 1. ฟังก์ชันส่งคำสั่ง APDU และรองรับ Get Response (0x61) แบบถูกต้อง 100%
    def transmit_with_retry(self, connection, apdu):
        data, sw1, sw2 = connection.transmit(apdu)
        if sw1 == 0x61:
            # ดึงข้อมูลส่วนที่เหลือตามจำนวนที่ sw2 บอก
            more_data, sw1, sw2 = connection.transmit([0x00, 0xC0, 0x00, 0x00, sw2])
            return more_data, sw1, sw2
        return data, sw1, sw2

    # ✨ ฟังก์ชันแก้ทาง AttributeError: สร้างขึ้นมารองรับกรณีปุ่มเรียกหา read_smartcard
    def read_smartcard(self):
        """ตัวเชื่อมส่งต่อไปยังฟังก์ชันอ่านสมาร์ทการ์ดตัวจริง"""
        self.read_smartcard_data()

    def read_smartcard_data(self):
        """ระบบดึงข้อมูลชิปการ์ดแบบ Offline (ระดับ PRO: แก้ไขพิกัด ศาสนา และ ความยาวที่อยู่ให้เป๊ะ 100%)"""
        from smartcard.System import readers
        import re
        import numpy as np
        import cv2
        from tkinter import messagebox

        available_readers = readers()
        if not available_readers:
            messagebox.showwarning(
                "ไม่พบเครื่องอ่าน",
                "กรุณาเสียบสาย USB เครื่อง HawkEye และเช็คบัตรประชาชนให้เรียบร้อยครับ",
            )
            return

        reader = available_readers[0]
        try:
            connection = reader.createConnection()
            connection.connect()

            SELECT_APPLET = [
                0x00,
                0xA4,
                0x04,
                0x00,
                0x08,
                0xA0,
                0x00,
                0x00,
                0x00,
                0x54,
                0x48,
                0x00,
                0x01,
            ]
            self.transmit_with_retry(connection, SELECT_APPLET)

            # 🧹 เคลียร์ข้อมูลเก่า
            for entry in [
                self.ent_id,
                self.ent_prefix_th,
                self.ent_name_th,
                self.ent_lastname_th,
                self.ent_prefix_en,
                self.ent_name_en,
                self.ent_lastname_en,
                self.ent_dob,
                self.ent_religion,
                self.ent_issue,
                self.ent_expiry,
                self.ent_subdist,
                self.ent_district,
                self.ent_province,
            ]:
                if entry and entry.winfo_exists():
                    entry.delete(0, "end")
            if hasattr(self, "txt_address") and self.txt_address.winfo_exists():
                self.txt_address.delete("1.0", "end")

            months = [
                "",
                "ม.ค.",
                "ก.พ.",
                "มี.ค.",
                "เม.ย.",
                "พ.ค.",
                "มิ.ย.",
                "ก.ค.",
                "ส.ค.",
                "ก.ย.",
                "ต.ค.",
                "พ.ย.",
                "ธ.ค.",
            ]

            def get_data(cmd):
                data, sw1, sw2 = self.transmit_with_retry(connection, cmd)
                if sw1 == 0x90:
                    return bytes(data).decode("tis-620", errors="ignore").strip()
                return ""

            # ========================================================
            # 🚨 APDU (HEX Offsets) ฉบับมาตรฐานกรมการปกครอง (เป๊ะ 100%)
            # ========================================================
            raw_cid = get_data([0x80, 0xB0, 0x00, 0x04, 0x02, 0x00, 0x0D])
            raw_name_th = get_data([0x80, 0xB0, 0x00, 0x11, 0x02, 0x00, 0x64])
            raw_name_en = get_data([0x80, 0xB0, 0x00, 0x75, 0x02, 0x00, 0x64])
            raw_dob = get_data([0x80, 0xB0, 0x00, 0xD9, 0x02, 0x00, 0x08])
            raw_issue = get_data(
                [0x80, 0xB0, 0x01, 0x67, 0x02, 0x00, 0x08]
            )  # วันออกบัตร (8 bytes)
            raw_expire = get_data(
                [0x80, 0xB0, 0x01, 0x6F, 0x02, 0x00, 0x08]
            )  # วันหมดอายุ (8 bytes)

            # ✨ 🟢 แก้ไข: ชี้เป้าศาสนาที่ 01 77 (2 ไบต์)
            raw_rel = get_data([0x80, 0xB0, 0x01, 0x77, 0x02, 0x00, 0x02])
            # ✨ 🟢 แก้ไข: ชี้เป้าที่อยู่ 15 79 ขยายความยาวเป็น 160 ไบต์ (A0)
            raw_addr = get_data([0x80, 0xB0, 0x15, 0x79, 0x02, 0x00, 0xA0])

            # ========================================================
            # 📸 ดึงรูปภาพใบหน้าจากชิปการ์ด
            # ========================================================
            photo_bytes = bytearray()
            for i in range(20):
                cmd_photo = [0x80, 0xB0, 0x01 + i, 0x7B - i, 0x02, 0x00, 0xFF]
                p_data, sw1, sw2 = self.transmit_with_retry(connection, cmd_photo)
                if p_data:
                    photo_bytes.extend(p_data)

            if photo_bytes:
                nparr = np.frombuffer(photo_bytes, np.uint8)
                img_cv = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
                if img_cv is not None:
                    self.face_image_cv = img_cv
                    self.display_image_from_array(img_cv)

            # ========================================================
            # 🧠 แยกย้ายข้อมูลลงช่อง
            # ========================================================
            # 1. รหัส ปชช
            final_id = raw_cid.replace("#", " ").strip()
            if len(final_id) >= 13 and final_id.isdigit():
                self.ent_id.insert(
                    0,
                    f"{final_id[0]}-{final_id[1:5]}-{final_id[5:10]}-{final_id[10:12]}-{final_id[12]}",
                )
            else:
                self.ent_id.insert(0, final_id if final_id else "-")

            # 2. ชื่อ-นามสกุล TH
            th_parts = [
                p.strip() for p in raw_name_th.replace("#", " ").split() if p.strip()
            ]
            if len(th_parts) >= 3:
                self.ent_prefix_th.insert(0, th_parts[0])
                self.ent_name_th.insert(0, th_parts[1])
                self.ent_lastname_th.insert(0, " ".join(th_parts[2:]))
            elif len(th_parts) == 2:
                self.ent_prefix_th.insert(0, "-")
                self.ent_name_th.insert(0, th_parts[0])
                self.ent_lastname_th.insert(0, th_parts[1])

            # 3. ชื่อ-นามสกุล EN
            en_parts = [
                p.strip() for p in raw_name_en.replace("#", " ").split() if p.strip()
            ]
            if len(en_parts) >= 3:
                self.ent_prefix_en.insert(0, en_parts[0])
                self.ent_name_en.insert(0, en_parts[1])
                self.ent_lastname_en.insert(0, " ".join(en_parts[2:]))
            elif len(en_parts) == 2:
                self.ent_prefix_en.insert(0, "-")
                self.ent_name_en.insert(0, en_parts[0])
                self.ent_lastname_en.insert(0, en_parts[1])

            # 4. วันที่ (เกิด, ออกบัตร, หมดอายุ) แยกจัดการให้เป็นระเบียบ
            def format_date(raw_d):
                d_clean = raw_d.replace("#", "").strip()
                if d_clean and len(d_clean) == 8 and d_clean.isdigit():
                    if d_clean == "99999999":
                        return "ตลอดชีพ"
                    try:
                        m_idx = int(d_clean[4:6])
                        mo_text = months[m_idx] if 1 <= m_idx <= 12 else d_clean[4:6]
                        return f"{int(d_clean[6:8])} {mo_text} {d_clean[0:4]}"
                    except:
                        return d_clean
                return "-"

            self.ent_dob.insert(0, format_date(raw_dob))
            self.ent_issue.insert(0, format_date(raw_issue))
            self.ent_expiry.insert(0, format_date(raw_expire))

            # 6. ศาสนา (แก้ Map ให้ตรงตามบัตรที่เทอถืออยู่)
            rel_code = raw_rel.strip().replace("\x00", "").replace(" ", "")

            # ตารางนี้คือตัวตัดสินว่า รหัสอะไร จะให้โชว์คำว่าอะไร
            # ถ้าบัตรเทอส่ง '01' มาแล้วอยากให้โชว์ "อิสลาม" ก็แก้ตรงนี้เลยครับ
            religion_map = {
                "01": "อิสลาม",  # 🟢 แก้ตรงนี้เป็น อิสลาม ตามใจเทอเลย!
                "02": "อิสลาม",  # บางบัตรอาจใช้ 02
                "03": "คริสต์",
                "04": "พราหมณ์-ฮินดู",
                "05": "ซิกข์",
            }

            final_rel = religion_map.get(rel_code, f"รหัส:{rel_code}")
            self.ent_religion.insert(0, final_rel)

            # 6. ที่อยู่ (ยืดความยาวเก็บครบทุกตำบล)
            addr_clean = raw_addr.replace("#", " ").strip()
            subdist, dist, prov = "-", "-", "-"
            if sd_match := re.search(r"(ตำบล|แขวง)\s*([^\s]+)", addr_clean):
                subdist = sd_match.group(2)
            if d_match := re.search(r"(อำเภอ|เขต)\s*([^\s]+)", addr_clean):
                dist = d_match.group(2)
            if p_match := re.search(r"(จังหวัด)\s*([^\s]+)", addr_clean):
                prov = p_match.group(2)

            addr_main = re.sub(
                r"(ตำบล|แขวง|อำเภอ|เขต|จังหวัด).*", "", addr_clean
            ).strip()
            self.txt_address.insert("1.0", addr_main if addr_main else "-")
            self.ent_subdist.insert(0, subdist)
            self.ent_district.insert(0, dist)
            self.ent_province.insert(0, prov)

        except Exception as e:
            messagebox.showerror(
                "Error", f"เกิดข้อผิดพลาดในการดึงข้อมูลจากชิปการ์ด:\n{str(e)}"
            )

    def clear_data(self, keep_image=False):
        """ล้างข้อมูลทุกช่องบนหน้าต่างโปรแกรม และเคลียร์รูปภาพฝั่งซ้าย"""
        import tkinter as tk
        import customtkinter as ctk

        # 1. ล้างข้อมูลฝั่งบัตรประชาชน
        for entry in [
            self.ent_id,
            self.ent_prefix_th,
            self.ent_name_th,
            self.ent_lastname_th,
            self.ent_prefix_en,
            self.ent_name_en,
            self.ent_lastname_en,
            self.ent_dob,
            self.ent_religion,
            self.ent_issue,
            self.ent_expiry,
            self.ent_subdist,
            self.ent_district,
            self.ent_province,
        ]:
            if entry and entry.winfo_exists():
                entry.delete(0, "end")

        if hasattr(self, "txt_address") and self.txt_address.winfo_exists():
            self.txt_address.delete("1.0", "end")

        # 2. ✨ ล้างข้อมูลโฉนดที่ดินแบบเหมาเข่ง (หน้า, หลัง, รายละเอียดผู้ถือครอง ล้างเกลี้ยง!)
        if hasattr(self, "deed_fields"):
            for field in self.deed_fields:
                if hasattr(self, f"ent_{field}"):
                    entry = getattr(self, f"ent_{field}")
                    if entry and entry.winfo_exists():
                        entry.delete(0, "end")

        # 3. บล็อกล้างรูปภาพฝั่งซ้ายแบบปลอดภัยไร้พ่าย
        if not keep_image:
            if hasattr(self, "lbl_original") and self.lbl_original.winfo_exists():
                self.lbl_original.configure(
                    text="[ กรุณาอัปโหลดรูปภาพ หรือ เปิดกล้อง ]"
                )
                self.lbl_original._label.configure(image="")

            if hasattr(self, "memory_image"):
                del self.memory_image
            if hasattr(self, "last_saved_face_path"):
                self.last_saved_face_path = "-"

            self.current_frame = None

    def save_data(self):
        import openpyxl
        import os
        from datetime import datetime
        from tkinter import messagebox
        from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
        from openpyxl.utils import get_column_letter

        mode = self.scan_mode.get()
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        try:
            # ==========================================
            # --- ส่วนที่ 1: กรณีบันทึกข้อมูลบัตรประชาชน ---
            # ==========================================
            if mode == "id_card":
                id_card_num = self.ent_id.get().strip()
                if not id_card_num:
                    messagebox.showwarning(
                        "แจ้งเตือน",
                        "ไม่มีข้อมูลให้บันทึก!\n\nกรุณากด 'ประมวลผลข้อมูล (Run OCR)' ก่อนกดบันทึกครับ/ค่ะ",
                    )
                    return

                filename = "SIS_ID_Database.xlsx"
                wb = (
                    openpyxl.load_workbook(filename)
                    if os.path.exists(filename)
                    else openpyxl.Workbook()
                )

                ws = (
                    wb["ID_Card_Data"]
                    if "ID_Card_Data" in wb.sheetnames
                    else wb.create_sheet("ID_Card_Data")
                )
                if "Sheet" in wb.sheetnames and len(wb.sheetnames) > 1:
                    wb.remove(wb["Sheet"])

                # สร้างหัวตารางถ้าไฟล์เพิ่งถูกสร้าง
                if ws.max_row == 1 and ws.cell(1, 1).value is None:
                    headers = [
                        "ลำดับ",
                        "เลขบัตรประชาชน",
                        "ชื่อเต็ม(TH)",
                        "คำนำหน้า(TH)",
                        "ชื่อ(TH)",
                        "นามสกุล(TH)",
                        "ชื่อเต็ม(EN)",
                        "Prefix(EN)",
                        "ชื่อ(EN)",
                        "นามสกุล(EN)",
                        "วันเกิด",
                        "ศาสนา",
                        "วันที่ออกบัตร",
                        "วันหมดอายุ",
                        "ที่อยู่หลัก",
                        "ตำบล",
                        "อำเภอ",
                        "จังหวัด",
                        "รูปภาพใบหน้า",
                        "เวลาที่บันทึก",
                    ]
                    for col_num, header_title in enumerate(headers, 1):
                        ws.cell(row=1, column=col_num, value=header_title)

                    header_fill = PatternFill(
                        start_color="319980", end_color="319980", fill_type="solid"
                    )
                    header_font = Font(
                        name="Tahoma", size=11, bold=True, color="FFFFFF"
                    )
                    align_center = Alignment(horizontal="center", vertical="center")
                    thin_border = Border(
                        left=Side(style="thin"),
                        right=Side(style="thin"),
                        top=Side(style="thin"),
                        bottom=Side(style="thin"),
                    )

                    for col_num in range(1, len(headers) + 1):
                        cell = ws.cell(row=1, column=col_num)
                        cell.fill = header_fill
                        cell.font = header_font
                        cell.alignment = align_center
                        cell.border = thin_border

                    col_widths = [
                        8,
                        18,
                        25,
                        12,
                        15,
                        15,
                        25,
                        10,
                        15,
                        15,
                        12,
                        10,
                        12,
                        12,
                        35,
                        15,
                        15,
                        15,
                        15,
                        20,
                    ]
                    for i, width in enumerate(col_widths, 1):
                        ws.column_dimensions[get_column_letter(i)].width = width

                # 🟢 ✨ ระบบเช็คข้อมูลซ้ำ (Upsert Logic)
                target_row = None
                for row_idx in range(2, ws.max_row + 1):
                    # เช็คคอลัมน์ที่ 2 (เลขบัตรประชาชน) ว่าตรงกับที่กำลังจะเซฟไหม
                    if str(ws.cell(row=row_idx, column=2).value).strip() == id_card_num:
                        target_row = row_idx
                        break

                is_update = False
                if target_row is not None:
                    # ถ้าเจอข้อมูลเก่า ให้เด้งถามก่อนว่าจะเขียนทับไหม
                    confirm = messagebox.askyesno(
                        "พบข้อมูลในระบบแล้ว",
                        f"พบข้อมูลหมายเลขบัตร {id_card_num} ในฐานข้อมูลแล้ว\nคุณต้องการอัปเดตเป็นข้อมูลล่าสุดนี้หรือไม่?",
                    )
                    if not confirm:
                        return  # ยกเลิกการเซฟ
                    is_update = True
                    seq_number = ws.cell(
                        row=target_row, column=1
                    ).value  # ใช้ลำดับที่เดิม
                else:
                    # ถ้าเป็นข้อมูลใหม่ ให้ต่อท้ายแถวสุดท้าย
                    target_row = ws.max_row + 1
                    seq_number = ws.max_row if ws.max_row > 1 else 1

                # จัดการรูปลงเครื่อง
                cid = id_card_num.replace("-", "")
                face_link = (
                    self.save_face_image(self.face_image_cv, cid)
                    if hasattr(self, "face_image_cv")
                    else "-"
                )

                # เตรียมข้อมูล
                record = [
                    seq_number,
                    id_card_num,
                    f"{self.ent_prefix_th.get().strip()} {self.ent_name_th.get().strip()} {self.ent_lastname_th.get().strip()}".strip(),
                    self.ent_prefix_th.get().strip(),
                    self.ent_name_th.get().strip(),
                    self.ent_lastname_th.get().strip(),
                    f"{self.ent_prefix_en.get().strip()} {self.ent_name_en.get().strip()} {self.ent_lastname_en.get().strip()}".strip(),
                    self.ent_prefix_en.get().strip(),
                    self.ent_name_en.get().strip(),
                    self.ent_lastname_en.get().strip(),
                    self.ent_dob.get().strip(),
                    self.ent_religion.get().strip(),
                    self.ent_issue.get().strip(),
                    self.ent_expiry.get().strip(),
                    self.txt_address.get("1.0", "end").strip(),
                    self.ent_subdist.get().strip(),
                    self.ent_district.get().strip(),
                    self.ent_province.get().strip(),
                    "👉 Open File" if face_link != "-" else "-",
                    timestamp,
                ]

                # 🟢 บันทึกข้อมูลลงในแถวที่กำหนด (แถวใหม่ หรือ แถวเดิมที่ถูกเขียนทับ)
                for col_num, value in enumerate(record, 1):
                    ws.cell(row=target_row, column=col_num, value=value)

                # ตกแต่งเส้นตารางของแถวนั้นๆ
                thin_border = Border(
                    left=Side(style="thin"),
                    right=Side(style="thin"),
                    top=Side(style="thin"),
                    bottom=Side(style="thin"),
                )
                data_font = Font(name="Tahoma", size=10)
                align_left = Alignment(horizontal="left", vertical="center")
                align_center = Alignment(horizontal="center", vertical="center")

                for col_num in range(1, len(record) + 1):
                    cell = ws.cell(row=target_row, column=col_num)
                    cell.font = data_font
                    cell.border = thin_border
                    if col_num in [1, 2, 11, 12, 13, 14, 19, 20]:
                        cell.alignment = align_center
                    else:
                        cell.alignment = align_left

                if face_link != "-":
                    cell = ws.cell(row=target_row, column=19)
                    cell.hyperlink = face_link
                    cell.font = Font(
                        name="Tahoma", size=10, underline="single", color="0563C1"
                    )

                wb.save(filename)

                # แสดงข้อความสำเร็จที่ต่างกัน (เพิ่มใหม่ vs อัปเดตของเก่า)
                if is_update:
                    messagebox.showinfo(
                        "สำเร็จ", "อัปเดตข้อมูลบัตรประชาชนเรียบร้อยครับ"
                    )
                else:
                    messagebox.showinfo(
                        "สำเร็จ", "บันทึกข้อมูลบัตรประชาชนเรียบร้อยครับ"
                    )

            # ==========================================
            # --- ส่วนที่ 2: กรณีบันทึกข้อมูลโฉนดที่ดิน (Grid สีเขียว + 2 รูปภาพ) ---
            # ==========================================
            elif mode == "title_deed":
                deed_no = self.ent_deed_no.get().strip()
                if not deed_no:
                    messagebox.showwarning(
                        "แจ้งเตือน",
                        "ไม่มีข้อมูลให้บันทึก!\n\nกรุณากด 'ประมวลผลข้อมูล (Run OCR)' ก่อนกดบันทึกครับ/ค่ะ",
                    )
                    return

                filename = "SIS_Deed_Database.xlsx"
                wb = (
                    openpyxl.load_workbook(filename)
                    if os.path.isfile(filename)
                    else openpyxl.Workbook()
                )

                # =========================================================
                # 🟢 ✨ อัปเกรด: ตั้งชื่อ Sheet อัตโนมัติตามประเภทโฉนด
                # =========================================================
                selected_type = self.opt_deed_type.get()
                if "น.ส.4" in selected_type:
                    sheet_name = "นส4จ_ครุฑแดง"
                elif "น.ส.3 ก." in selected_type:
                    sheet_name = "นส3ก_ครุฑเขียว"
                else:
                    sheet_name = "นส3_ครุฑดำ"

                ws = (
                    wb[sheet_name]
                    if sheet_name in wb.sheetnames
                    else wb.create_sheet(sheet_name)
                )

                # ลบ Sheet ว่างๆ ที่ Excel ชอบสร้างแถมมาตอนแรกทิ้ง
                if "Sheet" in wb.sheetnames and len(wb.sheetnames) > 1:
                    wb.remove(wb["Sheet"])

                # 🟢 สร้างหัวข้อใหญ่ (Main Header) ให้เปลี่ยนชื่อตามประเภทโฉนดด้วย!
                if ws.max_row == 1 and ws.cell(1, 1).value is None:
                    ws.merge_cells("A1:K1")
                    main_title = ws.cell(
                        row=1,
                        column=1,
                        value=f"🟢 ฐานข้อมูล{selected_type} - Assiddiq Islamic Cooperative",
                    )
                    main_title.font = Font(
                        name="TH SarabunPSK",
                        size=16,
                        bold=True,
                        color="FFFFFF",
                        charset=222,
                    )
                    main_title.fill = PatternFill(
                        start_color="115e59", end_color="115e59", fill_type="solid"
                    )
                    main_title.alignment = Alignment(
                        horizontal="center", vertical="center"
                    )
                    ws.row_dimensions[1].height = 40
                # =========================================================

                # 🟢 ระบบเซฟรูปภาพเต็มใบและสร้างลิงก์ (ดึงจาก Cache หน้า-หลัง)
                import cv2
                import numpy as np
                import os

                if not os.path.exists("Deed_Images"):
                    os.makedirs("Deed_Images")

                safe_deed_no = deed_no.replace("/", "_") if deed_no else "Unknown"
                timestamp_file = datetime.now().strftime("%H%M%S")

                img_link_front = "-"
                img_link_back = "-"

                # 📸 เช็คและบันทึกภาพ "ด้านหน้า"
                if hasattr(self, "front_image_cache") and self.front_image_cache:
                    path_f = (
                        f"Deed_Images/Deed_{safe_deed_no}_{timestamp_file}_Front.jpg"
                    )
                    try:
                        cv2.imwrite(
                            path_f,
                            cv2.imdecode(
                                np.frombuffer(self.front_image_cache, np.uint8),
                                cv2.IMREAD_COLOR,
                            ),
                        )
                        img_link_front = path_f
                    except:
                        pass

                # 📸 เช็คและบันทึกภาพ "ด้านหลัง"
                if hasattr(self, "back_image_cache") and self.back_image_cache:
                    path_b = (
                        f"Deed_Images/Deed_{safe_deed_no}_{timestamp_file}_Back.jpg"
                    )
                    try:
                        cv2.imwrite(
                            path_b,
                            cv2.imdecode(
                                np.frombuffer(self.back_image_cache, np.uint8),
                                cv2.IMREAD_COLOR,
                            ),
                        )
                        img_link_back = path_b
                    except:
                        pass

                # ✨ จัดระเบียบความกว้างคอลัมน์ให้กว้างพอดีกับข้อมูล (ลดปัญหาข้อความโดนบีบ)
                for col in ["A", "D", "G", "J"]:
                    ws.column_dimensions[col].width = 18  # ช่องหัวข้อย่อย
                for col in ["B", "E", "H", "K"]:
                    ws.column_dimensions[col].width = (
                        25  # ✨ ช่องข้อมูล (ขยายเป็น 38 กว้างสะใจ!)
                    )
                for col in ["C", "F", "I"]:
                    ws.column_dimensions[col].width = 2  # ช่องไฟคั่นโซน

                target_start_row = None
                for row_idx in range(1, ws.max_row + 1):
                    if ws.cell(row=row_idx, column=1).value == "เลขที่โฉนด":
                        if str(ws.cell(row=row_idx, column=2).value).strip() == deed_no:
                            target_start_row = row_idx - 2
                            break

                is_update = False
                if target_start_row is not None:
                    confirm = messagebox.askyesno(
                        "พบข้อมูลในระบบแล้ว",
                        f"พบข้อมูลโฉนดที่ดินเลขที่ {deed_no} ในฐานข้อมูลแล้ว\nคุณต้องการอัปเดตเป็นข้อมูลชุดนี้หรือไม่?",
                    )
                    if not confirm:
                        return
                    is_update = True
                    current_row = target_start_row
                else:
                    current_row = ws.max_row + 2 if ws.max_row > 1 else 3

                # 📦 แพ็กข้อมูลเตรียมพิมพ์
                doc_data = [
                    ("ประเภทโฉนด", selected_type),
                    ("เลขที่", deed_no),
                    (
                        "เล่ม",
                        (
                            self.ent_deed_vol.get().strip()
                            if hasattr(self, "ent_deed_vol") and self.ent_deed_vol
                            else "-"
                        ),
                    ),
                    (
                        "หน้า",
                        (
                            self.ent_deed_page.get().strip()
                            if hasattr(self, "ent_deed_page") and self.ent_deed_page
                            else "-"
                        ),
                    ),
                    (
                        "อำเภอ",
                        (
                            self.ent_deed_district.get().strip()
                            if hasattr(self, "ent_deed_district")
                            and self.ent_deed_district
                            else "-"
                        ),
                    ),
                    (
                        "จังหวัด",
                        (
                            self.ent_deed_province.get().strip()
                            if hasattr(self, "ent_deed_province")
                            and self.ent_deed_province
                            else "-"
                        ),
                    ),
                ]

                # =======================================================
                # 🟢 ✨ แยกข้อมูล "ตำแหน่งที่ดิน" ตามประเภทโฉนดให้ถูกต้อง!
                # =======================================================
                if "น.ส.4" in selected_type:
                    loc_data = [
                        (
                            "ระวาง",
                            (
                                self.ent_loc_rawang.get().strip()
                                if hasattr(self, "ent_loc_rawang")
                                else "-"
                            ),
                        ),
                        (
                            "เลขที่ดิน",
                            (
                                self.ent_loc_land_no.get().strip()
                                if hasattr(self, "ent_loc_land_no")
                                else "-"
                            ),
                        ),
                        (
                            "หน้าสำรวจ",
                            (
                                self.ent_loc_survey.get().strip()
                                if hasattr(self, "ent_loc_survey")
                                else "-"
                            ),
                        ),
                        (
                            "ตำบล",
                            (
                                self.ent_loc_subdist.get().strip()
                                if hasattr(self, "ent_loc_subdist")
                                else "-"
                            ),
                        ),
                        (
                            "เนื้อที่ (หน้าโฉนด)",
                            (
                                self.ent_issue_area.get().strip()
                                if hasattr(self, "ent_issue_area")
                                else "-"
                            ),
                        ),
                    ]
                elif "น.ส.3 ก." in selected_type:
                    loc_data = [
                        (
                            "ระวางรูปถ่ายทางอากาศ",
                            (
                                self.ent_loc_rawang.get().strip()
                                if hasattr(self, "ent_loc_rawang")
                                else "-"
                            ),
                        ),
                        (
                            "หมายเลข",
                            (
                                self.ent_owner_house.get().strip()
                                if hasattr(self, "ent_owner_house")
                                else "-"
                            ),
                        ),
                        (
                            "แผ่นที่",
                            (
                                self.ent_loc_survey.get().strip()
                                if hasattr(self, "ent_loc_survey")
                                else "-"
                            ),
                        ),
                        (
                            "เลขที่ดิน",
                            (
                                self.ent_loc_land_no.get().strip()
                                if hasattr(self, "ent_loc_land_no")
                                else "-"
                            ),
                        ),
                        (
                            "ตำบล",
                            (
                                self.ent_loc_subdist.get().strip()
                                if hasattr(self, "ent_loc_subdist")
                                else "-"
                            ),
                        ),
                        (
                            "เนื้อที่ (หน้าโฉนด)",
                            (
                                self.ent_issue_area.get().strip()
                                if hasattr(self, "ent_issue_area")
                                else "-"
                            ),
                        ),
                    ]
                else:  # น.ส.3 ครุฑดำ
                    loc_data = [
                        (
                            "หมู่ที่",
                            (
                                self.ent_owner_moo.get().strip()
                                if hasattr(self, "ent_owner_moo")
                                else "-"
                            ),
                        ),
                        (
                            "ตำบล",
                            (
                                self.ent_loc_subdist.get().strip()
                                if hasattr(self, "ent_loc_subdist")
                                else "-"
                            ),
                        ),
                        (
                            "เนื้อที่ (หน้าโฉนด)",
                            (
                                self.ent_issue_area.get().strip()
                                if hasattr(self, "ent_issue_area")
                                else "-"
                            ),
                        ),
                    ]
                # =======================================================

                back_data = [
                    (
                        "วัน/เดือน/ปี",
                        (
                            self.ent_back_date.get().strip()
                            if hasattr(self, "ent_back_date")
                            else "-"
                        ),
                    ),
                    (
                        "ประเภทจดทะเบียน",
                        (
                            self.ent_back_type.get().strip()
                            if hasattr(self, "ent_back_type")
                            else "-"
                        ),
                    ),
                    (
                        "ผู้ให้สัญญา",
                        (
                            self.ent_back_grantor.get().strip()
                            if hasattr(self, "ent_back_grantor")
                            else "-"
                        ),
                    ),
                    (
                        "ผู้รับสัญญา",
                        (
                            self.ent_back_grantee.get().strip()
                            if hasattr(self, "ent_back_grantee")
                            else "-"
                        ),
                    ),
                    (
                        "เนื้อที่ตามสัญญา",
                        (
                            self.ent_back_area.get().strip()
                            if hasattr(self, "ent_back_area")
                            else "-"
                        ),
                    ),
                    (
                        "เนื้อที่คงเหลือ",
                        (
                            self.ent_back_remain.get().strip()
                            if hasattr(self, "ent_back_remain")
                            else "-"
                        ),
                    ),
                    (
                        "โฉนดใหม่",
                        (
                            self.ent_back_new_deed.get().strip()
                            if hasattr(self, "ent_back_new_deed")
                            else "-"
                        ),
                    ),
                    (
                        "เจ้าพนักงาน",
                        (
                            self.ent_back_officer.get().strip()
                            if hasattr(self, "ent_back_officer")
                            else "-"
                        ),
                    ),
                ]

                # ✨ เพิ่มช่องลิงก์ 2 ช่อง (หน้าและหลัง)
                sys_data = [
                    ("เวลาที่บันทึก", timestamp),
                    (
                        "ไฟล์รูปภาพ (ด้านหน้า)",
                        ("👉 Open File" if img_link_front != "-" else "-"),
                    ),
                    (
                        "ไฟล์รูปภาพ (ด้านหลัง)",
                        ("👉 Open File" if img_link_back != "-" else "-"),
                    ),
                ]

                def write_zone(start_row, col_offset, zone_title, data_list):
                    ws.merge_cells(
                        start_row=start_row,
                        start_column=col_offset,
                        end_row=start_row,
                        end_column=col_offset + 1,
                    )
                    cell_title = ws.cell(
                        row=start_row, column=col_offset, value=zone_title
                    )

                    # ✨ หัวข้อโซน: เติม charset=222 บังคับภาษาไทย
                    cell_title.font = Font(
                        name="TH Sarabun New",
                        size=16,
                        bold=True,
                        color="FFFFFF",
                        charset=222,
                    )
                    cell_title.fill = PatternFill(
                        start_color="319980", end_color="319980", fill_type="solid"
                    )
                    cell_title.alignment = Alignment(
                        horizontal="center", vertical="center"
                    )

                    thin_border = Border(
                        left=Side(style="thin"),
                        right=Side(style="thin"),
                        top=Side(style="thin"),
                        bottom=Side(style="thin"),
                    )
                    ws.cell(row=start_row, column=col_offset).border = thin_border
                    ws.cell(row=start_row, column=col_offset + 1).border = thin_border

                    r = start_row + 1
                    for key, val in data_list:
                        c1 = ws.cell(row=r, column=col_offset, value=key)
                        c2 = ws.cell(row=r, column=col_offset + 1, value=val)

                        # ✨ คอลัมน์ซ้าย (ชื่อฟิลด์): เติม charset=222
                        c1.font = Font(
                            name="TH Sarabun New", size=16, bold=True, charset=222
                        )
                        c1.fill = PatternFill(
                            start_color="e6f5f1", end_color="e6f5f1", fill_type="solid"
                        )
                        c1.alignment = Alignment(horizontal="center", vertical="center")

                        # ✨ คอลัมน์ขวา (ข้อมูล): เติม charset=222
                        c2.font = Font(name="TH Sarabun New", size=16, charset=222)
                        c2.alignment = Alignment(horizontal="left", vertical="center")

                        c1.border = thin_border
                        c2.border = thin_border

                        # สร้าง Link แยกตามประเภทรูปภาพ
                        if "ไฟล์รูปภาพ" in key and val != "-":
                            c2.hyperlink = (
                                img_link_front if "หน้า" in key else img_link_back
                            )
                            # ✨ ช่องลิงก์สีน้ำเงิน: เติม charset=222
                            c2.font = Font(
                                name="TH Sarabun New",
                                size=16,
                                underline="single",
                                color="0563C1",
                                charset=222,
                            )

                        r += 1
                    return r

                write_zone(current_row, 1, "📄 ข้อมูลโฉนดที่ดิน", doc_data)
                write_zone(current_row, 4, "📍 ตำแหน่งที่ดิน", loc_data)
                write_zone(current_row, 7, "🔄 สารบัญจดทะเบียน (หลัง)", back_data)
                write_zone(current_row, 10, "⏱️ ข้อมูลระบบ", sys_data)

                wb.save(filename)

                if is_update:
                    messagebox.showinfo(
                        "สำเร็จ", "อัปเดตข้อมูลโฉนดที่ดินเรียบร้อยแล้วครับ"
                    )
                else:
                    messagebox.showinfo(
                        "สำเร็จ", "บันทึกข้อมูลโฉนดที่ดินเรียบร้อยแล้วครับ"
                    )

            # เคลียร์ข้อมูลหลังเซฟเสร็จ
            self.clear_data()

            # ล้าง Cache รูปภาพเผื่อสแกนใบต่อไป
            if hasattr(self, "front_image_cache"):
                self.front_image_cache = None
            if hasattr(self, "back_image_cache"):
                self.back_image_cache = None

        except Exception as e:
            messagebox.showerror("Error", f"ไม่สามารถบันทึกข้อมูลได้:\n{str(e)}")

    def save_face_image(self, img_cv, citizen_id):
        """เซฟรูปใบหน้าที่ตัดขอบแล้วลงโฟลเดอร์แยกตามเลขบัตรประชาชน"""
        import os
        import cv2

        # สร้างโฟลเดอร์สำหรับเก็บรูปใบหน้า ถ้ายังไม่มีให้สร้างขึ้นมา
        if not os.path.exists("ID_Faces"):
            os.makedirs("ID_Faces")

        file_path = f"ID_Faces/{citizen_id}.jpg"
        try:
            # บันทึกรูปภาพลงเครื่อง
            cv2.imwrite(file_path, img_cv)
            return file_path
        except Exception as e:
            print(f"เซฟรูปใบหน้าไม่สำเร็จ: {e}")
            return "-"

    def patched_do_ocr():
        # แอบไปเปลี่ยนโมเดลใน Prompt ของเทอแบบเนียนๆ ก่อนเรียกฟังก์ชันจริง
        import inspect

        try:
            # ซ่อมแซมแบบยิงตรงเข้า API
            pass
        except:
            pass
        original_do_ocr()


# 🚨 โค้ดส่วนล่างสุดที่เป็น __main__ ให้ก๊อปแปะแทนที่ของเดิมให้หมดเลยนะจ๊ะ 🚨
if __name__ == "__main__":
    ctk.set_appearance_mode("Light")
    ctk.set_default_color_theme("green")

    root = ctk.CTk()
    app = SIS_App(root)

    original_do_ocr = app.do_ocr

    root.mainloop()

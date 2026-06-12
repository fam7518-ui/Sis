# โค้ดในไฟล์ theme.py
COLORS = {
    "bg_main": "#F4F7F6",        
    "bg_header": "#245949",      
    "frame_bg": "#FFFFFF",       
    "btn_primary": "#319980",    
    "btn_hover": "#247c66",      # <--- บรรทัดนี้แหละที่หายไป! ต้องมีลูกน้ำ (,) ต่อท้ายด้วยนะ
    "btn_secondary": "#E8F0EE",  
    "text_dark": "#1C2D27",      
    "text_muted": "#6B807A",     
    "border": "#D1E0DB"          
}

# สไตล์ช่องกรอกข้อมูล
ENTRY_STYLE = {
    "fg_color": "#F9FAFB",
    "border_color": "#D1D5DB",
    "border_width": 1,
    "corner_radius": 8,
    "text_color": "#1F2937",
}

# ฟอนต์ (ป้องกัน ImportError)
FONTS = {"main": ("Tahoma", 12), "header": ("Tahoma", 14, "bold")}

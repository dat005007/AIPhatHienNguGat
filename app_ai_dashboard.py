import streamlit as st
from streamlit_webrtc import webrtc_streamer, WebRtcMode, VideoProcessorBase, RTCConfiguration
import cv2
import threading
import time
import os
import av
import pandas as pd
import quan_ly_du_lieu as ql
from chuong_trinh_mediapipe import DrowsinessDetector
import plotly.graph_objects as go
from streamlit_autorefresh import st_autorefresh 
import queue
import hashlib # Thêm thư viện này để AI tạo mã nhớ đệm cho các câu nói đã phát, tránh lặp lại quá nhiều lần khi cùng một lỗi xảy ra liên tục.

# 👇 Thêm 2 thư viện mới cho Chị Google 👇
from gtts import gTTS
import pygame
import numpy as np
import requests

# Đảm bảo thư mục lưu video tồn tại
if not os.path.exists("recordings"):
    os.makedirs("recordings")

st.set_page_config(page_title="AI Giám Sát Lái Xe", layout="wide", page_icon="🚗", initial_sidebar_state="expanded")
def load_css(file_name):
    try:
        with open(file_name, "r", encoding="utf-8") as f:
            st.markdown(f"<style>{f.read()}</style>", unsafe_allow_html=True)
    except FileNotFoundError:
        pass


# =================================================================
# 🔔 GỬI THÔNG BÁO QUA NTFY.SH
# =================================================================
_NTFY_CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ntfy_config.json")

def _load_ntfy_config() -> dict:
    try:
        import json
        with open(_NTFY_CONFIG_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"bat": False, "topic": "", "nguong": 3}

def _save_ntfy_config(bat: bool, topic: str, nguong: int, nguong_keo_dai: int = 30) -> None:
    try:
        import json
        with open(_NTFY_CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump({"bat": bat, "topic": topic, "nguong": nguong, "nguong_keo_dai": nguong_keo_dai}, f, ensure_ascii=False)
    except Exception:
        pass

def gui_thong_bao_ntfy(topic: str, noi_dung: str, tieu_de: str = "Cảnh Báo Lái Xe") -> bool:
    """Gửi push notification qua ntfy.sh. Trả về True nếu thành công."""
    try:
        resp = requests.post(
            f"https://ntfy.sh/{topic}",
            data=noi_dung.encode("utf-8"),
            headers={
                "Title": tieu_de.encode("utf-8"),
                "Priority": "urgent",
                "Tags": "warning,car",
            },
            timeout=8
        )
        return resp.status_code == 200
    except Exception as e:
        print(f"Lỗi gửi ntfy: {e}")
        return False



# =================================================================
# 📖 HƯỚNG DẪN CÀI ĐẶT NTFY (MODAL DIALOG)
# =================================================================
@st.dialog("📱 Hướng Dẫn Cài Đặt Thông Báo Điện Thoại")
def huong_dan_ntfy():
    st.markdown("""
    #### Bước 1 — Cài app **ntfy** trên điện thoại người thân
    - **Android:** Tải trên [Google Play](https://play.google.com/store/apps/details?id=io.heckel.ntfy)
    - **iPhone:** Tải trên [App Store](https://apps.apple.com/app/ntfy/id1625396347)
    """)
    st.divider()
    st.markdown("""
    #### Bước 2 — Subscribe kênh
    1. Mở app ntfy trên điện thoại
    2. Nhấn nút **＋** (góc dưới phải)
    3. Gõ đúng **tên kênh** bạn đã đặt ở mục *Tên kênh* bên trên
    4. Nhấn **Subscribe**
    """)
    st.divider()
    st.markdown("""
    #### Bước 3 — Kiểm tra kết nối
    - Quay lại dashboard, nhấn **📤 Gửi thử**
    - Nếu điện thoại người thân **rung / hiện thông báo** → hoàn tất!
    """)
    st.divider()
    st.info("🤖 Sau khi cài xong, **tài xế không cần làm gì thêm** — AI tự gửi khi phát hiện ngủ gật!", icon="✅")
    if st.button("Đã hiểu, đóng lại", use_container_width=True, type="primary"):
        st.rerun()


# =================================================================
# 🤖 BỘ NÃO TRỢ LÝ GIỌNG NÓI AI (CÓ BỘ NHỚ ĐỆM - CHỐNG LAG 100%)
# =================================================================
class AIVoiceWorker:
    def __init__(self):
        self.q = queue.Queue()
        try: pygame.mixer.init()
        except: pass
        self.thread = threading.Thread(target=self._worker, daemon=True)
        self.thread.start()
        self.last_play = 0
        self.last_text = "" 
        self.is_processing = False
        self.volume = 1.0
        self.voice_tld = "com.vn"
        self.voice_slow = False
        self.enable_beep = True
        
        # 👇 MỚI: Tạo kho chứa giọng nói, không bao giờ bị xóa 👇
        if not os.path.exists("audio_cache"):
            os.makedirs("audio_cache")

    def _play_beep(self, frequency=880, duration=0.25):
        try:
            sample_rate = 44100
            frames = int(duration * sample_rate)
            t = np.linspace(0, duration, frames, endpoint=False)
            wave = np.sin(2 * np.pi * frequency * t)
            fade = np.linspace(1.0, 0.0, frames)
            wave = (wave * fade * 32767 * self.volume).astype(np.int16)
            stereo = np.column_stack([wave, wave])
            sound = pygame.sndarray.make_sound(stereo)
            sound.play()
            pygame.time.wait(int(duration * 1000) + 50)
        except Exception as e:
            print(f"Lỗi beep: {e}")

    def set_voice_settings(self, tld="com.vn", slow=False, beep=True):
        self.voice_tld = tld
        self.voice_slow = slow
        self.enable_beep = beep

    def _worker(self):
        while True:
            text = self.q.get()
            if text is None: break
            try:
                self.is_processing = True 
                
                # 1. Băm câu chữ + cài đặt giọng thành tên file độc nhất
                cache_key = f"{text}|{self.voice_tld}|{self.voice_slow}"
                text_hash = hashlib.md5(cache_key.encode('utf-8')).hexdigest()
                audio_file = f"audio_cache/{text_hash}.mp3"
                
                # 2. KIỂM TRA KHO: Nếu CHƯA CÓ file thì mới lên Google tải về!
                if not os.path.exists(audio_file):
                    tts = gTTS(text=text, lang='vi', tld=self.voice_tld, slow=self.voice_slow)
                    tts.save(audio_file)

                # 2b. Phát tiếng bíp trước nếu được bật
                if self.enable_beep:
                    self._play_beep()
                
                # 3. Phát âm thanh siêu tốc trực tiếp từ ổ cứng
                pygame.mixer.music.load(audio_file)
                pygame.mixer.music.set_volume(self.volume)
                pygame.mixer.music.play()
                
                while pygame.mixer.music.get_busy():
                    pygame.time.Clock().tick(10)
                
                try: pygame.mixer.music.unload()
                except: pass
                
                # ❌ ĐÃ BỎ LỆNH XÓA FILE! ĐỂ LẠI DÙNG CHO CÁC LẦN SAU ❌
                    
            except Exception as e:
                print(f"Lỗi AI Voice: {e}")
            finally:
                self.is_processing = False 
                self.q.task_done()

    def speak(self, text, interrupt=False):
        now = time.time()
        
        if text == self.last_text:
            if (now - self.last_play) < 7.0: 
                return 
                
        self.last_play = now
        self.last_text = text 
        
        if interrupt:
            try: pygame.mixer.music.stop()
            except: pass
            with self.q.mutex:
                self.q.queue.clear() 
        
        self.q.put(text)

    # ĐẢM BẢO DÒNG NÀY ĐƯỢC THỤT LỀ CÙNG CẤP VỚI 'def speak'
    def is_busy(self):
        return self.is_processing or pygame.mixer.music.get_busy()

    def set_volume(self, volume):
        self.volume = max(0.0, min(1.0, float(volume)))
        try:
            pygame.mixer.music.set_volume(self.volume)
        except:
            pass

# CHIÊU BÍ MẬT: Nhốt AI vào Session State
if "tro_ly_ai" not in st.session_state:
    st.session_state["tro_ly_ai"] = AIVoiceWorker()
tro_ly_ai = st.session_state["tro_ly_ai"]



def create_gauge_chart(score):
    import math

    # --- Màu sắc theo vùng ---
    if score >= 70:
        needle_color = "#00FF88"
        glow_color = "rgba(0,255,136,0.35)"
        score_color = "#00FF88"
        status_text = "AN TOÀN"
        status_color = "#00FF88"
    elif score >= 40:
        needle_color = "#FFD700"
        glow_color = "rgba(255,215,0,0.35)"
        score_color = "#FFD700"
        status_text = "CHÚ Ý"
        status_color = "#FFD700"
    else:
        needle_color = "#FF3333"
        glow_color = "rgba(255,51,51,0.45)"
        score_color = "#FF4444"
        status_text = "NGUY HIỂM"
        status_color = "#FF3333"

    fig = go.Figure()

    # --- Vẽ các vùng cung tròn (180° từ trái sang phải) ---
    # Hệ trục: 0 (điểm) = góc 180° (trái), 100 = góc 0° (phải)
    # score 0→100 ánh xạ góc 180°→0° (ngược chiều kim đồng hồ)
    def make_arc(val_start, val_end, r_inner, r_outer, color, n=60):
        """Tạo vùng cung tròn dạng filled shape."""
        a_start = math.radians(180 - val_start * 1.8)   # 0→180°, 100→0°
        a_end   = math.radians(180 - val_end   * 1.8)
        angles = [a_start + (a_end - a_start) * i / n for i in range(n + 1)]
        xs_outer = [r_outer * math.cos(a) for a in angles]
        ys_outer = [r_outer * math.sin(a) for a in angles]
        xs_inner = [r_inner * math.cos(a) for a in reversed(angles)]
        ys_inner = [r_inner * math.sin(a) for a in reversed(angles)]
        xs = xs_outer + xs_inner + [xs_outer[0]]
        ys = ys_outer + ys_inner + [ys_outer[0]]
        return xs, ys

    # Vùng nguy hiểm 0-40 (đỏ)
    xd, yd = make_arc(0, 40, 0.60, 0.90, "#CC0000")
    fig.add_trace(go.Scatter(x=xd, y=yd, fill="toself",
        fillcolor="rgba(180,0,0,0.75)", line=dict(width=0), hoverinfo="skip", showlegend=False))

    # Vùng cảnh báo 40-70 (vàng)
    xw, yw = make_arc(40, 70, 0.60, 0.90, "#AA8800")
    fig.add_trace(go.Scatter(x=xw, y=yw, fill="toself",
        fillcolor="rgba(200,160,0,0.75)", line=dict(width=0), hoverinfo="skip", showlegend=False))

    # Vùng an toàn 70-100 (xanh lá)
    xs2, ys2 = make_arc(70, 100, 0.60, 0.90, "#007700")
    fig.add_trace(go.Scatter(x=xs2, y=ys2, fill="toself",
        fillcolor="rgba(0,160,60,0.75)", line=dict(width=0), hoverinfo="skip", showlegend=False))

    # --- Đường viền mờ ngoài cùng ---
    xbg, ybg = make_arc(0, 100, 0.58, 0.92, "#222222")
    fig.add_trace(go.Scatter(x=xbg, y=ybg, fill="toself",
        fillcolor="rgba(0,0,0,0)", line=dict(color="rgba(255,255,255,0.12)", width=1.5),
        hoverinfo="skip", showlegend=False))

    # --- Vạch tick và nhãn số ---
    tick_vals = [0, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100]
    tick_labels = ['0','','20','','40','','60','','80','','100']
    for val, label in zip(tick_vals, tick_labels):
        angle = math.radians(180 - val * 1.8)
        is_major = (val % 20 == 0)
        r_tick_out = 0.92
        r_tick_in  = 0.88 if is_major else 0.90
        r_label    = 0.99
        x0 = r_tick_in  * math.cos(angle)
        y0 = r_tick_in  * math.sin(angle)
        x1 = r_tick_out * math.cos(angle)
        y1 = r_tick_out * math.sin(angle)
        fig.add_trace(go.Scatter(
            x=[x0, x1], y=[y0, y1],
            mode="lines",
            line=dict(color="rgba(255,255,255,0.85)", width=2.5 if is_major else 1.2),
            hoverinfo="skip", showlegend=False
        ))
        if label:
            fig.add_annotation(
                x=r_label * math.cos(angle),
                y=r_label * math.sin(angle),
                text=f"<b>{label}</b>",
                showarrow=False,
                font=dict(size=10, color="rgba(255,255,255,0.85)", family="Arial"),
                xanchor="center", yanchor="middle"
            )

    # --- Vạch cảnh báo đỏ tại 40 ---
    warn_angle = math.radians(180 - 40 * 1.8)
    xw0 = 0.56 * math.cos(warn_angle); yw0 = 0.56 * math.sin(warn_angle)
    xw1 = 0.94 * math.cos(warn_angle); yw1 = 0.94 * math.sin(warn_angle)
    fig.add_trace(go.Scatter(
        x=[xw0, xw1], y=[yw0, yw1],
        mode="lines",
        line=dict(color="#FF2222", width=3),
        hoverinfo="skip", showlegend=False
    ))

    # --- Kim chỉ (Needle) ---
    needle_angle = math.radians(180 - score * 1.8)
    # Thân kim
    nx_tip  =  0.82 * math.cos(needle_angle)
    ny_tip  =  0.82 * math.sin(needle_angle)
    nx_base = -0.12 * math.cos(needle_angle)
    ny_base = -0.12 * math.sin(needle_angle)

    # Vẽ "bóng" kim (glow effect)
    offset = 0.012
    perp_angle = needle_angle + math.pi / 2
    nx_l1 = nx_tip  + offset * math.cos(perp_angle)
    ny_l1 = ny_tip  + offset * math.sin(perp_angle)
    nx_r1 = nx_tip  - offset * math.cos(perp_angle)
    ny_r1 = ny_tip  - offset * math.sin(perp_angle)
    nx_l2 = nx_base + offset * 2.5 * math.cos(perp_angle)
    ny_l2 = ny_base + offset * 2.5 * math.sin(perp_angle)
    nx_r2 = nx_base - offset * 2.5 * math.cos(perp_angle)
    ny_r2 = ny_base - offset * 2.5 * math.sin(perp_angle)

    # Tam giác kim (filled)
    fig.add_trace(go.Scatter(
        x=[nx_l1, nx_r1, nx_r2, nx_l2, nx_l1],
        y=[ny_l1, ny_r1, ny_r2, ny_l2, ny_l1],
        fill="toself",
        fillcolor=glow_color,
        line=dict(width=0),
        hoverinfo="skip", showlegend=False
    ))
    fig.add_trace(go.Scatter(
        x=[nx_l1, nx_r1, nx_r2, nx_l2, nx_l1],
        y=[ny_l1, ny_r1, ny_r2, ny_l2, ny_l1],
        fill="toself",
        fillcolor=needle_color,
        line=dict(color=needle_color, width=1),
        hoverinfo="skip", showlegend=False
    ))

    # --- Trục kim (hub cap) ---
    hub_r = 0.07
    hub_angles = [math.radians(i * 10) for i in range(37)]
    hx = [hub_r * math.cos(a) for a in hub_angles]
    hy = [hub_r * math.sin(a) for a in hub_angles]
    fig.add_trace(go.Scatter(x=hx, y=hy, fill="toself",
        fillcolor="#1a1a2e", line=dict(color=needle_color, width=2),
        hoverinfo="skip", showlegend=False))
    # Điểm chính giữa hub
    fig.add_trace(go.Scatter(x=[0], y=[0], mode="markers",
        marker=dict(size=10, color=needle_color, symbol="circle"),
        hoverinfo="skip", showlegend=False))

    # --- Số điểm ở giữa ---
    fig.add_annotation(
        x=0, y=-0.30,
        text=f"<b>{int(score)}</b>",
        showarrow=False,
        font=dict(size=52, color=score_color, family="Arial Black, Arial"),
        xanchor="center", yanchor="middle"
    )
    # --- Nhãn trạng thái ---
    fig.add_annotation(
        x=0, y=-0.52,
        text=f"<b>{status_text}</b>",
        showarrow=False,
        font=dict(size=13, color=status_color, family="Arial"),
        xanchor="center", yanchor="middle"
    )

    fig.update_layout(
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        xaxis=dict(visible=False, range=[-1.15, 1.15]),
        yaxis=dict(visible=False, range=[-0.70, 1.05], scaleanchor="x", scaleratio=1),
        height=260,
        margin=dict(l=10, r=10, t=10, b=10),
        showlegend=False,
    )
    return fig

class CameraProcessor(VideoProcessorBase):
    def __init__(self):
        self._latest_img = None
        self._overlay_state = {"ear": 0, "mar": 0, "drowsy_warning": False, "yawn_warning": False, "face_found": False}
        self._lock = threading.Lock()
        self.night_mode_active = False
        self.phien_id = ql.tao_phien_quay()
        self.detector = DrowsinessDetector(phien_id=self.phien_id)
        self.eye_time_threshold = 2.0
        self.video_writer = None
        # 👉 LƯU CHUẨN WEBM
        self.video_path = f"recordings/session_{self.phien_id}_{int(time.time())}.webm"
        self.is_running = True
        self.worker_thread = threading.Thread(target=self._analysis_worker, daemon=True)
        self.worker_thread.start()

    def _analysis_worker(self):
        while self.is_running:
            img = None
            current_night_mode = False
            current_eye_time_threshold = 2.0
            with self._lock:
                if self._latest_img is not None: img = self._latest_img.copy()
                current_night_mode = self.night_mode_active
                current_eye_time_threshold = self.eye_time_threshold
                # Giữ cố định EAR/MAR để ổn định nhận diện, riêng thời gian ngủ gật cho phép người dùng chỉnh ở sidebar.
                self.detector.ear_threshold = 0.20 
                self.detector.mar_threshold = 0.50
                self.detector.eye_time_threshold = float(current_eye_time_threshold)
            
            if img is not None:
                state = self.detector.analyze_frame(img, use_night_mode=current_night_mode)
                with self._lock: self._overlay_state = state
            time.sleep(0.1) 

    def recv(self, frame):
        img = frame.to_ndarray(format="bgr24")
        img = cv2.flip(img, 1)
        with self._lock:
            self._latest_img = img.copy()
            try: self.night_mode_active = st.session_state.get("night_mode_state", False)
            except: self.night_mode_active = False
            current_state = self._overlay_state.copy()

        if self.video_writer is None:
            h, w, _ = img.shape
            # 👉 BỘ MÃ HÓA VP80 CHO WEB
            fourcc = cv2.VideoWriter_fourcc(*'VP80')
            self.video_writer = cv2.VideoWriter(self.video_path, fourcc, 10.0, (w, h))
            ql.cap_nhat_tep_video(self.phien_id, self.video_path)

        img_with_overlay = self.detector.draw_overlay(img, current_state)
        if self.video_writer is not None: self.video_writer.write(img_with_overlay)
        return av.VideoFrame.from_ndarray(img_with_overlay, format="bgr24")

    def on_ended(self):
        self.is_running = False
        if self.video_writer is not None: self.video_writer.release()
        ql.dong_phien_quay(self.phien_id)

def main():
    load_css("style.css")

    if "ngu_gat_giay_nguong" not in st.session_state:
        st.session_state["ngu_gat_giay_nguong"] = 2.0
    if "am_luong_ai" not in st.session_state:
        st.session_state["am_luong_ai"] = 80
    if "giong_viet" not in st.session_state:
        st.session_state["giong_viet"] = "com.vn"
    if "toc_do_cham" not in st.session_state:
        st.session_state["toc_do_cham"] = False
    if "bat_tieng_bip" not in st.session_state:
        st.session_state["bat_tieng_bip"] = True
    # Thời điểm camera bắt đầu chạy — dùng để tính grace period tránh cảnh báo giả
    if "cam_bat_dau_ts" not in st.session_state:
        st.session_state["cam_bat_dau_ts"] = 0.0

    # --- CẤU HÌNH NTFY (nạp từ file khi khởi động) ---
    _cfg = _load_ntfy_config()
    if "ntfy_bat_thong_bao" not in st.session_state:
        st.session_state["ntfy_bat_thong_bao"] = _cfg["bat"]
    if "ntfy_topic" not in st.session_state:
        st.session_state["ntfy_topic"] = _cfg["topic"]
    if "ntfy_nguong_lan" not in st.session_state:
        st.session_state["ntfy_nguong_lan"] = _cfg["nguong"]
    if "ntfy_lan_gui_cuoi" not in st.session_state:
        st.session_state["ntfy_lan_gui_cuoi"] = 0.0
    if "ntfy_lan_gui_cuoi_lt" not in st.session_state:   # cooldown riêng cho trigger LIÊN TIếP
        st.session_state["ntfy_lan_gui_cuoi_lt"] = 0.0
    if "ntfy_lan_gui_cuoi_kd" not in st.session_state:   # cooldown riêng cho trigger KÉO DÀI
        st.session_state["ntfy_lan_gui_cuoi_kd"] = 0.0
    if "ntfy_dem_lien_tiep" not in st.session_state:
        st.session_state["ntfy_dem_lien_tiep"] = 0
    if "ntfy_cam_truoc" not in st.session_state:
        st.session_state["ntfy_cam_truoc"] = "binh_thuong"
    if "ntfy_tinh_tu" not in st.session_state:
        st.session_state["ntfy_tinh_tu"] = 0.0
    if "ntfy_episode_bat_dau" not in st.session_state:
        st.session_state["ntfy_episode_bat_dau"] = 0.0
    if "ntfy_nguong_keo_dai" not in st.session_state:
        st.session_state["ntfy_nguong_keo_dai"] = _cfg.get("nguong_keo_dai", 30)
    if "ntfy_da_gui_keo_dai" not in st.session_state:
        st.session_state["ntfy_da_gui_keo_dai"] = False  # cờ: tránh gửi lặp trong cùng episode

    tro_ly_ai.set_volume(st.session_state["am_luong_ai"] / 100.0)
    tro_ly_ai.set_voice_settings(
        tld=st.session_state["giong_viet"],
        slow=st.session_state["toc_do_cham"],
        beep=st.session_state["bat_tieng_bip"]
    )

    # --- SIDEBAR ---
    st.sidebar.title("⚙️ Bảng Điều Khiển")
    st.sidebar.markdown("---")
    use_night_mode = st.sidebar.checkbox("🌙 Chế độ Ban đêm (Tăng sáng)", value=False)
    st.session_state["night_mode_state"] = use_night_mode
    st.sidebar.markdown("---")

    st.sidebar.subheader("📍 Điều Hướng")
    menu_selection = st.sidebar.radio(
        "Chọn không gian làm việc:",
        ("🎥 Trạm Lái Xe (Trực Tiếp)", "📊 Trạm Quản Lý (Thống Kê)", "⚙️ Trạm Cài Đặt")
    )
    st.sidebar.markdown("---")
    # === KHỞI TẠO BỘ ĐẾM SỰ KIỆN CHO BÁO CÁO CUỐI CA ===
    if "dem_ngu_gat" not in st.session_state:
        st.session_state["dem_ngu_gat"] = 0
        st.session_state["dem_ngap"] = 0
        st.session_state["vua_ket_thuc_ca"] = False

    st.sidebar.subheader("⏱️ Hẹn Giờ Ca Lái Xe")
    st.sidebar.caption("AI sẽ tự động tắt camera khi hết giờ.")
    
    # Giao diện chọn giờ, phút
    col_gio, col_phut = st.sidebar.columns(2)
    with col_gio:
        chon_gio = st.number_input("Giờ", min_value=0, max_value=24, value=0, step=1)
    with col_phut:
        chon_phut = st.number_input("Phút", min_value=0, max_value=59, value=0, step=1)
    
    # Nút bấm bắt đầu hẹn giờ
    if st.sidebar.button("Bắt đầu hẹn giờ", use_container_width=True):
        tong_giay = (chon_gio * 3600) + (chon_phut * 60)
        if tong_giay > 0:
            st.session_state["thoi_gian_ket_thuc"] = time.time() + tong_giay
            st.session_state["camera_duoc_phep_chay"] = True
            st.session_state["dem_ngu_gat"] = 0 # Xóa bộ đếm, bắt đầu ca mới
            st.session_state["dem_ngap"] = 0
            st.session_state["vua_ket_thuc_ca"] = False
            st.sidebar.success(f"Đã hẹn giờ: {chon_gio}h {chon_phut}m")
        else:
            st.sidebar.warning("Vui lòng chọn thời gian > 0")
            
    # Nút hủy hẹn giờ khẩn cấp
    if st.sidebar.button("Hủy hẹn / Tắt Camera", use_container_width=True):
        st.session_state["thoi_gian_ket_thuc"] = 0
        # Nếu camera đang chạy mà bị ép tắt -> Đánh dấu là Vừa kết thúc để AI đọc báo cáo!
        if st.session_state.get("camera_duoc_phep_chay", False) == True:
            st.session_state["vua_ket_thuc_ca"] = True
        st.session_state["camera_duoc_phep_chay"] = False
        st.rerun()

    # Mặc định lúc mới vào web là cho phép bật camera (chưa hẹn giờ)
    if "camera_duoc_phep_chay" not in st.session_state:
        st.session_state["camera_duoc_phep_chay"] = True
        st.session_state["thoi_gian_ket_thuc"] = 0
    


    # =========================================================
    # 🧠  ĐẾM GIỜ VÀ BÁO CÁO NGẦM (CHẠY MỌI LÚC MỌI NƠI)
    # =========================================================
    thoi_gian_con_lai = 0
    if st.session_state.get("thoi_gian_ket_thuc", 0) > 0:
        thoi_gian_con_lai = st.session_state["thoi_gian_ket_thuc"] - time.time()
        if thoi_gian_con_lai <= 0:
            st.session_state["camera_duoc_phep_chay"] = False
            st.session_state["thoi_gian_ket_thuc"] = 0 # Reset đồng hồ
            st.session_state["vua_ket_thuc_ca"] = True # Cờ báo hiệu gọi AI
            st.rerun() 

    # GỌI AI ĐỌC BÁO CÁO (Dù bạn đang ở Tab nào nó cũng đọc!)
    if st.session_state.get("vua_ket_thuc_ca", False):
        ngu_gat = st.session_state.get("dem_ngu_gat", 0)
        ngap = st.session_state.get("dem_ngap", 0)
        
        if ngu_gat > 0:
            loi_danh_gia = f"AI ghi nhận bạn đã ngủ gật {ngu_gat} lần. Mức độ cảnh báo Đỏ. Bạn bắt buộc phải chợp mắt một lúc trước khi tiếp tục lái xe!"
        elif ngap > 0:
            loi_danh_gia = f"AI ghi nhận bạn có dấu hiệu mệt mỏi và ngáp {ngap} lần. Mức độ cảnh báo Vàng. Hãy uống một chút nước hoặc vươn vai nhé!"
        else:
            loi_danh_gia = "Tuyệt vời! Bạn đã duy trì sự tập trung tối đa 100 phần trăm. Không có vi phạm nào!"

        cau_chot = f"Tiến trình giám sát đã kết thúc. Báo cáo tổng kết ca lái xe: {loi_danh_gia} Chúc bạn vạn dặm bình an."
        
        tro_ly_ai.speak(cau_chot, interrupt=True)
        st.session_state["vua_ket_thuc_ca"] = False # Đọc xong xóa cờ ngay
    # =========================================================

    # ================= GIAO DIỆN TÀI XẾF =================
    if menu_selection == "🎥 Trạm Lái Xe (Trực Tiếp)":
        st.title("🚗 AI Giám Sát Lái Xe & Cảnh Báo Ngủ Gật")
        col_cam, col_info = st.columns([1.4, 1], gap="medium")
        banner_placeholder = col_info.empty()

        with col_cam:
            st.markdown("<h3 class='cam-heading'>📷 Giám Sát Hành Vi (Live)</h3>", unsafe_allow_html=True)
            
            # Hiển thị đồng hồ đếm ngược (nếu đang hẹn giờ)
            if thoi_gian_con_lai > 0:
                phut_con_lai = int(thoi_gian_con_lai // 60)
                giay_con_lai = int(thoi_gian_con_lai % 60)
                st.info(f"⏳ Thời gian giám sát còn lại: **{phut_con_lai} phút {giay_con_lai} giây**")
            
            # ================= QUYẾT ĐỊNH HIỂN THỊ CAMERA =================
            ctx = None 
            
            if st.session_state.get("camera_duoc_phep_chay", True):
                RTC_CONFIGURATION = RTCConfiguration(
                    {"iceServers": [{"urls": ["stun:stun.l.google.com:19302"]}]}
                )
                ctx = webrtc_streamer(
                    key="drowsiness-cam",
                    mode=WebRtcMode.SENDRECV,
                    video_processor_factory=CameraProcessor,
                    media_stream_constraints={"video": True, "audio": False},
                    async_processing=True,
                    rtc_configuration=RTC_CONFIGURATION
                )
            else:
                # Giao diện siêu gọn gàng khi tắt Camera
                st.warning("⚠️ Camera đang tắt. Vui lòng thiết lập hẹn giờ ở cột trái hoặc ấn nút bên dưới để mở tự do.")
                if st.button("Mở Camera (Chạy tự do)", use_container_width=True):
                    st.session_state["camera_duoc_phep_chay"] = True
                    st.session_state["dem_ngu_gat"] = 0 
                    st.session_state["dem_ngap"] = 0
                    st.rerun()

        fatigue_score = 85 
        banner_class = "banner-trang-thai"
        banner_title = "🛡️ SAFE MODE • GIÁM SÁT ỔN ĐỊNH"
        banner_desc = "Ai hoạt động bình thường • Chúc bạn vạn dặm bình an!"
        cam_border_color = "#4CAF50" 
        
        checklist_title = "✅ Checklist An Toàn"
        checklist_content = (
            "<p style='margin: 8px 0;'>🚗 <b>Giữ khoảng cách</b> an toàn với xe trước.</p>"
            "<p style='margin: 8px 0;'>💺 <b>Điều chỉnh ghế</b>, gương chiếu hậu phù hợp.</p>"
            "<p style='margin: 8px 0;'>🎵 <b>Mở nhạc nhẹ</b> hoặc trao đổi để tỉnh táo.</p>"
            "<p style='margin: 8px 0;'>🛑 <b>Dừng nghỉ</b> ngay nếu cảm thấy quá mệt.</p>"
        )

        # 👉 THÊM "ctx is not None": Kiểm tra xem camera có đang bật không mới cho chạy AI
        if ctx is not None and ctx.state.playing:
            # Ghi nhận thời điểm bắt đầu camera lần này (reset mỗi khi camera vừa khởi động lại)
            if st.session_state.get("cam_bat_dau_ts", 0) == 0:
                st.session_state["cam_bat_dau_ts"] = time.time()
            st_autorefresh(interval=1000, key="cam_refresh")
            
            if ctx.video_processor:
                # Đồng bộ ngưỡng từ sidebar vào bộ xử lý camera đang chạy.
                ctx.video_processor.eye_time_threshold = float(st.session_state["ngu_gat_giay_nguong"])
                state = ctx.video_processor._overlay_state
                
                # 1. LẤY TRẠNG THÁI CAMERA (SỰ THẬT)
                cam_face = state.get("face_found", False) 
                cam_drowsy = state["drowsy_warning"]
                cam_yawn = state["yawn_warning"]
                
                # ==========================================
                # 2. CHUYỂN CAMERA THÀNH TRẠNG THÁI LỖI/AN TOÀN
                if not cam_face:
                    loi_thuc_te = "mat_mat"
                elif cam_drowsy:
                    loi_thuc_te = "ngu_gat"
                elif cam_yawn:
                    loi_thuc_te = "ngap"
                else:
                    loi_thuc_te = "binh_thuong"

                truoc_do = st.session_state.get("trang_thai_luu_tru", "binh_thuong")
                # Grace period 4 giây đầu khi camera vừa bật — tránh cảnh báo giả do khởi động chậm
                vua_moi_bat_app = (time.time() - st.session_state.get("cam_bat_dau_ts", 0) < 4.0)
                ai_dang_ban = tro_ly_ai.is_busy()
                loi_hien_thi = loi_thuc_te

                # ── NTFY: cập nhật bộ đếm LIÊN TIẾP (chạy mỗi frame) ───────────────
                _ntfy_truoc = st.session_state.get("ntfy_cam_truoc", "binh_thuong")
                if loi_thuc_te == "ngu_gat" and _ntfy_truoc != "ngu_gat":
                    st.session_state["ntfy_dem_lien_tiep"] += 1
                    st.session_state["ntfy_episode_bat_dau"] = time.time()
                elif loi_thuc_te != "ngu_gat" and _ntfy_truoc == "ngu_gat":
                    st.session_state["ntfy_tinh_tu"] = time.time()
                    st.session_state["ntfy_da_gui_keo_dai"] = False
                else:
                    if (
                        st.session_state["ntfy_tinh_tu"] > 0
                        and time.time() - st.session_state["ntfy_tinh_tu"] > 120
                        and st.session_state["ntfy_dem_lien_tiep"] > 0
                    ):
                        st.session_state["ntfy_dem_lien_tiep"] = 0
                st.session_state["ntfy_cam_truoc"] = loi_thuc_te

                # ── NTFY: kiểm tra KÉO DÀI (chạy mỗi frame khi đang ngủ) ─────────────
                if (
                    loi_thuc_te == "ngu_gat"
                    and st.session_state.get("ntfy_bat_thong_bao", False)
                    and st.session_state.get("ntfy_topic", "")
                    and not st.session_state.get("ntfy_da_gui_keo_dai", False)
                    and st.session_state.get("ntfy_episode_bat_dau", 0.0) > 0
                ):
                    _keo_dai = time.time() - st.session_state["ntfy_episode_bat_dau"]
                    _nguong_kd = float(st.session_state.get("ntfy_nguong_keo_dai", 30))
                    _cd_ok = (time.time() - st.session_state.get("ntfy_lan_gui_cuoi_kd", 0.0) > 10)
                    if _keo_dai >= _nguong_kd and _cd_ok:
                        _topic = st.session_state["ntfy_topic"]
                        _gio = time.strftime("%H:%M:%S")
                        _tin = (
                            f"🚨 Tài xế có dấu hiệu ngủ gật KÉO DÀI!\n"
                            f"⏱ Đang nhắm mắt liên tục ~{int(_keo_dai)} giây\n"
                            f"🕐 Thời điểm: {_gio}\n"
                            f"→ Vui lòng gọi kiểm tra ngay!"
                        )
                        threading.Thread(
                            target=gui_thong_bao_ntfy,
                            args=(_topic, _tin),
                            daemon=True
                        ).start()
                        st.session_state["ntfy_lan_gui_cuoi"] = time.time()
                        st.session_state["ntfy_lan_gui_cuoi_kd"] = time.time()
                        st.session_state["ntfy_da_gui_keo_dai"] = True

                # Khi vừa vào trạng thái lỗi mới: tăng bộ đếm và gửi cảnh báo liên tiếp nếu đủ ngưỡng
                if loi_thuc_te != "binh_thuong" and loi_thuc_te != truoc_do:
                    if loi_thuc_te == "ngu_gat":
                        st.session_state["dem_ngu_gat"] += 1
                    elif loi_thuc_te == "ngap":
                        st.session_state["dem_ngap"] += 1

                    nguong_ntfy = int(st.session_state.get("ntfy_nguong_lan", 3))
                    so_lan_lt = st.session_state.get("ntfy_dem_lien_tiep", 0)
                    nguong_giay = float(st.session_state.get("ngu_gat_giay_nguong", 2.0))
                    tong_lan_ca = int(st.session_state.get("dem_ngu_gat", 0))
                    episode_giay = int(time.time() - st.session_state.get("ntfy_episode_bat_dau", time.time()))
                    cooldown_ok = (time.time() - st.session_state.get("ntfy_lan_gui_cuoi_lt", 0.0) > 10)
                    if (
                        st.session_state.get("ntfy_bat_thong_bao", False)
                        and so_lan_lt >= nguong_ntfy
                        and cooldown_ok
                        and st.session_state.get("ntfy_topic", "")
                    ):
                        topic = st.session_state["ntfy_topic"]
                        gio = time.strftime("%H:%M:%S")
                        tin = (
                            f"⚠️ Tài xế ngủ gật {so_lan_lt} lần LIÊN TIẾP!\n"
                            f"⏱ Ngưỡng phát hiện: nhắm mắt ≥ {nguong_giay:.0f} giây\n"
                            f"💤 Episode hiện tại kéo dài ~{episode_giay}s\n"
                            f"📋 Tổng lần trong ca: {tong_lan_ca} lần\n"
                            f"🕐 Thời điểm: {gio}\n"
                            f"→ Kiểm tra người lái ngay!"
                        )
                        threading.Thread(
                            target=gui_thong_bao_ntfy,
                            args=(topic, tin),
                            daemon=True
                        ).start()
                        st.session_state["ntfy_lan_gui_cuoi"] = time.time()
                        st.session_state["ntfy_lan_gui_cuoi_lt"] = time.time()
                        st.session_state["ntfy_dem_lien_tiep"] = 0
                elif loi_thuc_te == "binh_thuong" and ai_dang_ban and truoc_do != "binh_thuong":
                    # Camera đã an toàn nhưng AI còn đang đọc cảnh báo cũ -> giữ banner cũ tới khi đọc xong
                    loi_hien_thi = truoc_do

                st.session_state["trang_thai_luu_tru"] = loi_hien_thi
                # ==========================================
                # 👉 XỬ LÝ GIAO DIỆN & ÂM THANH DỰA TRÊN LOI_HIEN_THI
                # ==========================================
                _now_ts = time.time()
                # Khởi tạo bộ đếm cooldown lặp cảnh báo
                if "cb_lan_cuoi_mat_mat" not in st.session_state: st.session_state["cb_lan_cuoi_mat_mat"] = 0.0
                if "cb_lan_cuoi_ngu_gat" not in st.session_state: st.session_state["cb_lan_cuoi_ngu_gat"] = 0.0
                if "cb_lan_cuoi_ngap" not in st.session_state: st.session_state["cb_lan_cuoi_ngap"] = 0.0

                if loi_hien_thi == "mat_mat":
                    _la_lan_dau = (loi_thuc_te == "mat_mat" and loi_thuc_te != truoc_do)
                    # Lặp lại ngay khi AI nói xong và vẫn còn vi phạm (cách ít nhất 1s tránh gọi trùng frame)
                    _het_cd = (loi_thuc_te == "mat_mat" and not tro_ly_ai.is_busy() and _now_ts - st.session_state["cb_lan_cuoi_mat_mat"] > 1)
                    if not vua_moi_bat_app and (_la_lan_dau or _het_cd):
                        tro_ly_ai.last_text = ""
                        tro_ly_ai.speak("Cảnh báo khẩn cấp! Không tìm thấy khuôn mặt tài xế. Vui lòng nhìn thẳng vào camera ngay lập tức!", interrupt=True)
                        st.session_state["cb_lan_cuoi_mat_mat"] = _now_ts
                    
                    fatigue_score = 0  
                    banner_class = "banner-nguy-hiem"
                    banner_title = "❓ MẤT TẦM NHÌN • KHÔNG THẤY TÀI XẾ!"
                    banner_desc = "AI mất dấu khuôn mặt. Vui lòng ngồi đúng tư thế và không che khuất camera!"
                    cam_border_color = "#FF0000" 
                    
                    checklist_title = "⚠️ Hướng Dẫn Khắc Phục"
                    checklist_content = (
                        "<p style='margin: 8px 0; color: #FF4444;'>👀 <b>Nhìn thẳng</b> vào camera phía trước.</p>"
                        "<p style='margin: 8px 0;'>💡 <b>Kiểm tra ánh sáng</b> trong cabin xe.</p>"
                        "<p style='margin: 8px 0;'>🧢 <b>Cởi bỏ mũ/kính râm</b> nếu chúng che khuất toàn bộ mắt.</p>"
                        "<p style='margin: 8px 0;'>📹 <b>Chỉnh lại góc quay</b> của thiết bị giám sát.</p>"
                    )
                
                elif loi_hien_thi == "ngu_gat":
                    _la_lan_dau = (loi_thuc_te == "ngu_gat" and loi_thuc_te != truoc_do)
                    # Lặp lại ngay khi AI nói xong và vẫn còn ngủ gật
                    _het_cd = (loi_thuc_te == "ngu_gat" and not tro_ly_ai.is_busy() and _now_ts - st.session_state["cb_lan_cuoi_ngu_gat"] > 1)
                    if _la_lan_dau or _het_cd:
                        tro_ly_ai.last_text = ""
                        tro_ly_ai.speak("Cảnh báo khẩn cấp! Phát hiện tài xế đang ngủ gật. Yêu cầu tấp vào lề ngay lập tức!", interrupt=True)
                        st.session_state["cb_lan_cuoi_ngu_gat"] = _now_ts
                    
                    fatigue_score = 15
                    banner_class = "banner-nguy-hiem"
                    banner_title = "🚨 NGUY HIỂM • PHÁT HIỆN NGỦ GẬT!"
                    banner_desc = "Tài xế đang nhắm mắt quá lâu. Yêu cầu dừng xe nghỉ ngơi ngay lập tức!"
                    cam_border_color = "#FF0000" 
                    
                    checklist_title = "🚨 HÀNH ĐỘNG KHẨN CẤP"
                    checklist_content = (
                        "<p style='margin: 8px 0; color: #FF4444;'>🛑 <b>TẤP VÀO LỀ NGAY LẬP TỨC!</b> Không cố lái.</p>"
                        "<p style='margin: 8px 0;'>😴 <b>Ngủ chợp mắt</b> 15-20 phút.</p>"
                        "<p style='margin: 8px 0;'>🚶‍♂️ <b>Xuống xe vươn vai</b>, rửa mặt bằng nước lạnh.</p>"
                        "<p style='margin: 8px 0;'>📞 <b>Đổi tài xế</b> hoặc gọi người hỗ trợ.</p>"
                    )
                
                elif loi_hien_thi == "ngap":
                    _la_lan_dau = (loi_thuc_te == "ngap" and loi_thuc_te != truoc_do)
                    # Lặp lại ngay khi AI nói xong và vẫn còn ngáp
                    _het_cd = (loi_thuc_te == "ngap" and not tro_ly_ai.is_busy() and _now_ts - st.session_state["cb_lan_cuoi_ngap"] > 1)
                    if _la_lan_dau or _het_cd:
                        tro_ly_ai.last_text = ""
                        tro_ly_ai.speak("Bạn đang có dấu hiệu mệt mỏi. Hãy chú ý tập trung hoặc uống một chút nước nhé!", interrupt=True)
                        st.session_state["cb_lan_cuoi_ngap"] = _now_ts
                    
                    fatigue_score = 45
                    banner_class = "banner-canh-bao"
                    banner_title = "⚠️ CẢNH BÁO • DẤU HIỆU MỆT MỎI"
                    banner_desc = "Phát hiện tài xế ngáp liên tục. Vui lòng tăng cường sự tập trung."
                    cam_border_color = "#FFFF00" 
                    
                    checklist_title = "⚠️ Biện Pháp Khắc Phục"
                    checklist_content = (
                        "<p style='margin: 8px 0;'>☕ <b>Uống cà phê</b> hoặc nước lạnh.</p>"
                        "<p style='margin: 8px 0;'>🪟 <b>Mở hé cửa sổ</b> để lấy không khí.</p>"
                        "<p style='margin: 8px 0;'>🗣️ <b>Trò chuyện</b> với người đi cùng.</p>"
                        "<p style='margin: 8px 0;'>🛑 <b>Chuẩn bị dừng chân</b> tại trạm kế tiếp.</p>"
                    )
                
                else: # TRẠNG THÁI 4: BÌNH THƯỜNG TRỞ LẠI
                    if not vua_moi_bat_app and truoc_do != "binh_thuong": 
                        # Xuống được đây tức là: Camera đã Xanh, và Miệng AI đã ngậm (ĐỌC XONG CÂU LỖI)
                        if truoc_do == "mat_mat":
                            tro_ly_ai.last_text = "" 
                            tro_ly_ai.speak("AI đã nhận diện lại khuôn mặt. Giám sát an toàn tiếp tục.", interrupt=True)
                        elif truoc_do == "ngu_gat":
                            tro_ly_ai.last_text = ""
                            tro_ly_ai.speak("Sự kiện ngủ gật đã kết thúc. Lời khuyên: Hãy tấp vào lề ngủ chợp mắt 15 phút, hoặc rửa mặt bằng nước lạnh để đảm bảo an toàn.", interrupt=True)
                        elif truoc_do == "ngap":
                            tro_ly_ai.last_text = ""
                            tro_ly_ai.speak("Trạng thái đã ổn định. Lời khuyên: Hãy uống một chút nước, mở hé cửa sổ hoặc trò chuyện với người đi cùng để tỉnh táo hơn.", interrupt=True)
                    
                    # Reset bộ đếm lặp cảnh báo và cập nhật sạch bộ nhớ
                    st.session_state["cb_lan_cuoi_mat_mat"] = 0.0
                    st.session_state["cb_lan_cuoi_ngu_gat"] = 0.0
                    st.session_state["cb_lan_cuoi_ngap"] = 0.0
                    st.session_state["trang_thai_luu_tru"] = "binh_thuong"

        # Khi camera không chạy → reset timer để lần bật tiếp theo có grace period đầy đủ
        if ctx is None or not ctx.state.playing:
            st.session_state["cam_bat_dau_ts"] = 0.0

        banner_placeholder.markdown(f"""
            <div class="{banner_class}">
                <h3>{banner_title}</h3>
                <p>{banner_desc}</p>
            </div>
            """, unsafe_allow_html=True)
            
        st.markdown(f"""
            <style>
            iframe[title*="webrtc"] {{
                border-color: {cam_border_color} !important;
                box-shadow: 0px 0px 20px {cam_border_color} !important;
            }}
            </style>
        """, unsafe_allow_html=True)

        with col_info:
            st.subheader("🧠 Trạng Thái Tập Trung")
            fig = create_gauge_chart(fatigue_score)
            st.plotly_chart(fig, width="stretch", config={'displayModeBar': False})

            st.subheader(checklist_title)
            st.markdown(f"""
                <div class="checklist-box">
                    {checklist_content}
                </div>
                """, unsafe_allow_html=True)

   # ================= GIAO DIỆN CÀI ĐẶT =================
    elif menu_selection == "⚙️ Trạm Cài Đặt":
        # ── HERO HEADER ─────────────────────────────────────────────
        st.markdown("""
            <div class="settings-hero">
                <div class="settings-hero-icon">⚙️</div>
                <div class="settings-hero-text">
                    <h1 class="settings-hero-title">Trung Tâm Cài Đặt</h1>
                    <p class="settings-hero-sub">Tinh chỉnh AI · Giọng nói · Cảnh báo điện thoại · Khôi phục mặc định</p>
                </div>
            </div>
        """, unsafe_allow_html=True)

        # ── QUICK NAV ────────────────────────────────────────────────
        st.markdown("""
            <div class="settings-nav">
                <span class="snav-badge snav-detect">🎯 Phát Hiện</span>
                <span class="snav-badge snav-sound">🔊 Âm Thanh</span>
                <span class="snav-badge snav-voice">🎙️ Giọng Đọc</span>
                <span class="snav-badge snav-notify">🔔 Điện Thoại</span>
                <span class="snav-badge snav-reset">🔄 Khôi Phục</span>
            </div>
        """, unsafe_allow_html=True)

        # ── SECTION 1: PHÁT HIỆN NGỦ GẬT ───────────────────────────────
        with st.container(border=True):
            st.markdown('<span class="marker-detect" style="display:none"></span>', unsafe_allow_html=True)
            col_ng_hdr, col_ng_ctrl = st.columns([1, 1.6])
            with col_ng_hdr:
                st.markdown("""
                    <div class="sec-header">
                        <div class="sec-icon icon-detect">🎯</div>
                        <div>
                            <div class="sec-title">Phát Hiện Ngủ Gật</div>
                            <div class="sec-sub">Thời gian nhắm mắt tối thiểu để kích hoạt cảnh báo</div>
                        </div>
                    </div>
                """, unsafe_allow_html=True)
            with col_ng_ctrl:
                col_slider_ng, col_val_ng = st.columns([4, 1])
                with col_slider_ng:
                    nguong_moi = st.slider(
                        "Ngưỡng (giây)",
                        min_value=1.0, max_value=8.0,
                        value=float(st.session_state["ngu_gat_giay_nguong"]),
                        step=0.5,
                        help="Tăng → giảm độ nhạy (ít cảnh báo). Giảm → tăng độ nhạy (cảnh báo sớm hơn).",
                        label_visibility="collapsed"
                    )
                    st.session_state["ngu_gat_giay_nguong"] = nguong_moi
                    col_lo, col_hi = st.columns(2)
                    col_lo.caption("🟢 **1–2.5s** · Nhạy cao")
                    col_hi.caption("🟡 **3–8s** · Ít báo nhầm")
                with col_val_ng:
                    # Màu và nhãn thay đổi theo ngưỡng
                    if nguong_moi <= 2.0:
                        _c_ng, _lbl_ng = "#4CAF50", "NHẠY"
                    elif nguong_moi <= 4.0:
                        _c_ng, _lbl_ng = "#FF4B4B", "CHUẨN"
                    else:
                        _c_ng, _lbl_ng = "#FFA500", "THẤP"
                    st.markdown(f"""
                        <div class="settings-val-box" style="border-color:{_c_ng};color:{_c_ng};">
                            <span class="svb-label">{_lbl_ng}</span>
                            <span class="svb-number">{nguong_moi:.1f}s</span>
                        </div>
                    """, unsafe_allow_html=True)


        # ── SECTION 2: ÂM THANH TRỢ LÝ AI ──────────────────────────────
        with st.container(border=True):
            st.markdown('<span class="marker-sound" style="display:none"></span>', unsafe_allow_html=True)
            col_al_hdr, col_al_ctrl = st.columns([1, 1.6])
            with col_al_hdr:
                st.markdown("""
                    <div class="sec-header">
                        <div class="sec-icon icon-sound">🔊</div>
                        <div>
                            <div class="sec-title">Âm Thanh Trợ Lý AI</div>
                            <div class="sec-sub">Âm lượng giọng cảnh báo và kiểm tra thiết bị</div>
                        </div>
                    </div>
                """, unsafe_allow_html=True)
            with col_al_ctrl:
                col_slider_al, col_val_al = st.columns([4, 1])
                with col_slider_al:
                    am_luong_moi = st.slider(
                        "Âm lượng (%)",
                        min_value=0, max_value=100,
                        value=int(st.session_state["am_luong_ai"]),
                        step=5,
                        help="0 = tắt tiếng hoàn toàn. 100 = mức lớn nhất.",
                        label_visibility="collapsed"
                    )
                    st.session_state["am_luong_ai"] = am_luong_moi
                    tro_ly_ai.set_volume(am_luong_moi / 100.0)
                    if st.button("▶️ Kiểm Tra Giọng AI Ngay", use_container_width=True,
                                 help="Nghe thử giọng đọc cảnh báo với âm lượng vừa chỉnh."):
                        tro_ly_ai.speak("Xin chào! Đây là giọng đọc cảnh báo của AI. Âm lượng hiện tại đang hoạt động tốt!", interrupt=True)
                        st.toast("🔊 Đang phát thử giọng AI...", icon="🎙️")
                with col_val_al:
                    if am_luong_moi == 0:   icon_al, mau_al = "🔇", "#555555"
                    elif am_luong_moi < 40: icon_al, mau_al = "🔈", "#FFA500"
                    elif am_luong_moi < 75: icon_al, mau_al = "🔉", "#00E5FF"
                    else:                   icon_al, mau_al = "🔊", "#4CAF50"
                    st.markdown(f"""
                        <div class="settings-val-box" style="border-color:{mau_al};color:{mau_al};">
                            <span style="display:block;font-size:1.1rem;margin-bottom:2px;">{icon_al}</span>
                            <span class="svb-number">{am_luong_moi}%</span>
                        </div>
                    """, unsafe_allow_html=True)
            st.markdown("<div style='height:12px'></div>", unsafe_allow_html=True)

        # ── SECTION 3: GIỌNG ĐỌC AI ─────────────────────────────────────
        with st.container(border=True):
            st.markdown('<span class="marker-voice" style="display:none"></span>', unsafe_allow_html=True)
            st.markdown("""
                <div class="sec-header">
                    <div class="sec-icon icon-voice">🎙️</div>
                    <div>
                        <div class="sec-title">Tùy Chỉnh Giọng Đọc AI</div>
                        <div class="sec-sub">Giọng đọc, tốc độ phát âm, hiệu ứng tiếng bíp cảnh báo</div>
                    </div>
                </div>
            """, unsafe_allow_html=True)
            # ↓ Khoảng cách TRÊN gạch ngang — tăng px để đẩy gạch xuống, giảm để kéo lên
            st.markdown("<div style='height:40px'></div>", unsafe_allow_html=True)
            st.divider()
            # ↑ Gạch ngang phân cách — khoảng cách DƯỚI gạch do Streamlit tự thêm (~16px), không chỉnh được trực tiếp

            _pad_v_l, _col_v, _pad_v_r = st.columns([0.04, 0.92, 0.04])
            with _col_v:
                col_v1, col_v2 = st.columns([1, 1])
                with col_v1:
                    st.markdown("<div style='height:40px'></div>", unsafe_allow_html=True)
                    giong_chon = st.radio(
                        "Chọn giọng đọc tiếng Việt:",
                        options=["com.vn", "com"],
                        format_func=lambda x: "🇻🇳 Giọng miền Nam (com.vn)" if x == "com.vn" else "🌐 Giọng Bắc / Quốc tế (com)",
                        index=0 if st.session_state["giong_viet"] == "com.vn" else 1,
                        help="com.vn = giọng Google Việt Nam. com = giọng Google quốc tế."
                    )
                    st.session_state["giong_viet"] = giong_chon
                with col_v2:
                    st.markdown("<div style='height:55px'></div>", unsafe_allow_html=True)
                    toc_do_cham = st.toggle(
                        "🐢 Đọc chậm & rõ hơn",
                        value=st.session_state["toc_do_cham"],
                        help="Bật để AI đọc chậm, dễ nghe hơn trong môi trường ồn ào."
                    )
                    st.session_state["toc_do_cham"] = toc_do_cham
                    st.markdown("<div style='height:18px'></div>", unsafe_allow_html=True)
                    bat_tieng_bip = st.toggle(
                        "🔔 Tiếng bíp trước cảnh báo",
                        value=st.session_state["bat_tieng_bip"],
                        help="Phát tiếng bíp ngắn trước mỗi câu cảnh báo."
                    )
                    st.session_state["bat_tieng_bip"] = bat_tieng_bip
                tro_ly_ai.set_voice_settings(
                    tld=st.session_state["giong_viet"],
                    slow=st.session_state["toc_do_cham"],
                    beep=st.session_state["bat_tieng_bip"]
                )
                st.markdown("<div style='height:0px'></div>", unsafe_allow_html=True)
                col_test1, col_test2 = st.columns(2)
                with col_test1:
                    if st.button("▶️ Nghe thử giọng vừa chọn", use_container_width=True):
                        ten_giong = "Giọng miền Nam" if giong_chon == "com.vn" else "Giọng Bắc / Quốc tế"
                        toc_do_chu = "chậm" if toc_do_cham else "bình thường"
                        tro_ly_ai.speak(f"Xin chào! Đây là {ten_giong}, tốc độ {toc_do_chu}. Cảnh báo khẩn cấp, phát hiện tài xế đang ngủ gật!", interrupt=True)
                        st.toast(f"🎙️ Đang phát thử: {ten_giong} – {toc_do_chu}...", icon="🔊")
                with col_test2:
                    giong_con_lai = "com" if giong_chon == "com.vn" else "com.vn"
                    ten_giong_con_lai = "Giọng Bắc / Quốc tế" if giong_chon == "com.vn" else "Giọng miền Nam"
                    if st.button(f"🔄 So sánh với {ten_giong_con_lai}", use_container_width=True):
                        tro_ly_ai.set_voice_settings(tld=giong_con_lai, slow=toc_do_cham, beep=False)
                        tro_ly_ai.speak(f"Xin chào! Đây là {ten_giong_con_lai}, tốc độ {'chậm' if toc_do_cham else 'bình thường'}. Cảnh báo khẩn cấp, phát hiện tài xế đang ngủ gật!", interrupt=True)
                        tro_ly_ai.set_voice_settings(tld=giong_chon, slow=toc_do_cham, beep=bat_tieng_bip)
                        st.toast(f"🎙️ Đang phát thử: {ten_giong_con_lai} (so sánh)...", icon="🔄")
                st.markdown("<div style='height:22px'></div>", unsafe_allow_html=True)
                st.markdown('<div class="voice-info-hint" style="background:rgba(28,131,225,0.15);border:1px solid rgba(28,131,225,0.35);border-radius:8px;padding:0 1rem;height:40px;display:flex;align-items:center;gap:0.5rem;box-sizing:border-box;color:rgb(184,229,255);font-size:0.875rem;margin:0;line-height:normal;">ℹ️ &nbsp;💡 Nhấn hai nút trên để so sánh trực tiếp hai giọng và chọn giọng phù hợp.</div>', unsafe_allow_html=True)
                st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)


        # ── SECTION 4: THÔNG BÁO ĐIỆN THOẠI (TỰ ĐỘNG)
        with st.container(border=True):
            st.markdown('<span class="marker-zalo" style="display:none"></span>', unsafe_allow_html=True)
            prev_ntfy_bat = st.session_state.get("ntfy_bat_thong_bao", False)
            prev_ntfy_topic = st.session_state.get("ntfy_topic", "")
            prev_nguong_lan = int(st.session_state.get("ntfy_nguong_lan", 3))
            prev_nguong_keo_dai = int(st.session_state.get("ntfy_nguong_keo_dai", 30))
            col_z_hdr, col_z_toggle = st.columns([1, 0.35])
            with col_z_hdr:
                st.markdown("""
                    <div class="sec-header">
                        <div class="sec-icon icon-zalo">🔔</div>
                        <div>
                            <div class="sec-title">Cài Báo Điện Thoại (Tự Động)</div>
                            <div class="sec-sub">AI tự gửi cho người thân / giám sát khi tài xế ngủ gật quá ngưỡng — tài xế không cần làm gì</div>
                        </div>
                    </div>
                """, unsafe_allow_html=True)
            with col_z_toggle:
                st.markdown("<div style='height:10px'></div>", unsafe_allow_html=True)
                ntfy_bat = st.toggle(
                    "🔔 Bật tự động cảnh báo",
                    value=st.session_state["ntfy_bat_thong_bao"],
                    help="Khi bật, AI TỰ GỬI đến điện thoại người thân. Tài xế không cần làm gì thêm."
                )
            st.divider()

            # ===== CHỖ CHỈNH KÍCH THƯỚC KHUNG CON (THÔNG BÁO ĐIỆN THOẠI) =====
            # 1) Chỉnh độ rộng tổng vùng chứa bên trong card:
            #    - Tăng số giữa (0.92) để vùng nội dung rộng hơn
            #    - Tăng 2 số hai bên (0.04) để tạo lề nhiều hơn
            _pad_z_l, _col_z, _pad_z_r = st.columns([0.04, 0.92, 0.04])

            # 2) Chỉnh độ rộng 2 ô con trong mỗi hàng:
            #    - [1, 1] = 2 ô bằng nhau
            #    - Ví dụ [1.2, 0.8] = ô trái rộng hơn ô phải
            ntfy_subcell_width_ratio = [1, 1]

            # 3) Chỉnh chiều cao ô trạng thái (hàng 3, cột trái)
            #    - Đổi số 38 để tăng/giảm chiều cao ô
            ntfy_status_box_height_px = 38

            with _col_z:
                col_z1, col_z2 = st.columns(ntfy_subcell_width_ratio)
                with col_z1:
                    # Badge bộ đếm tích hợp thẳng vào label
                    dem_lt = int(st.session_state.get("ntfy_dem_lien_tiep", 0))
                    _nguong_hien_tai = int(st.session_state["ntfy_nguong_lan"])
                    if dem_lt == 0:
                        _badge = (f"<span style='background:rgba(30,120,60,0.40);color:#81c784;"
                                  f"padding:1px 9px;border-radius:10px;font-weight:700;"
                                  f"font-size:0.78rem;white-space:nowrap;'>🟢 {dem_lt}/{_nguong_hien_tai}</span>")
                    elif dem_lt >= _nguong_hien_tai:
                        _badge = (f"<span style='background:rgba(200,30,30,0.50);color:#ff8080;"
                                  f"padding:1px 9px;border-radius:10px;font-weight:700;"
                                  f"font-size:0.78rem;white-space:nowrap;'>🔴 {dem_lt}/{_nguong_hien_tai}</span>")
                    else:
                        _badge = (f"<span style='background:rgba(200,100,0,0.45);color:#ffb347;"
                                  f"padding:1px 9px;border-radius:10px;font-weight:700;"
                                  f"font-size:0.78rem;white-space:nowrap;'>🟠 {dem_lt}/{_nguong_hien_tai}</span>")
                    st.markdown(
                        f"<div style='font-size:0.84rem;font-weight:600;color:#c8c8c8;"
                        f"margin-bottom:4px;display:flex;align-items:center;gap:8px;flex-wrap:wrap;'>"
                        f"⚠️ Gửi sau bao nhiêu lần ngủ LIÊN TIẾP?&nbsp;{_badge}</div>",
                        unsafe_allow_html=True
                    )
                    nguong_lan = st.number_input(
                        "nguong_lan_hidden",
                        min_value=1, max_value=20,
                        value=prev_nguong_lan,
                        step=1,
                        label_visibility="collapsed",
                        key="ntfy_nguong_lan_input",
                        help=(
                            "AI đếm số lần ngủ gật liên tiếp (không bị tỉnh lại lâu). "
                            "Khi đủ số lần này → gửi ngay. Bộ đếm reset về 0 sau khi gửi và khi tài xế tỉnh −2 phút."
                        )
                    )

                with col_z2:
                    ntfy_topic = st.text_input(
                        "📱 Tên kênh — người thân cài app ntfy và subscribe kênh này",
                        value=st.session_state["ntfy_topic"],
                        placeholder="VD: bao-hieu-xe-anh-minh-2026",
                        help=(
                            "Đặt tên bất kỳ, dài để khó đoán. "
                            "Người nhận cài app ntfy (Android/iOS) rồi subscribe đúng tên kênh này. "
                            "Tài xế không cần cài app."
                        )
                    )

            with _col_z:
                # HÀNG 2: cột trái = label + status box | cột phải = label + number_input
                col_z3, col_z4 = st.columns(ntfy_subcell_width_ratio)
                with col_z3:
                    st.markdown(
                        "<div style='font-size:0.84rem;font-weight:600;color:#c8c8c8;"
                        "margin-bottom:4px;display:flex;align-items:center;gap:8px;'>📡 Trạng thái tự gửi</div>",
                        unsafe_allow_html=True
                    )
                    thoi_gian_gui = st.session_state.get("ntfy_lan_gui_cuoi", 0.0)
                    _ntfy_topic_safe = st.session_state.get("ntfy_topic", "")
                    if thoi_gian_gui > 0:
                        gio_str = time.strftime('%H:%M:%S', time.localtime(thoi_gian_gui))
                        label = f"📨 Đã tự gửi lúc {gio_str}"
                    elif ntfy_bat and _ntfy_topic_safe:
                        label = "⏳ Đang chờ... tự gửi khi tài xế ngủ!"
                    else:
                        label = "🔕 Chưa bật hoặc chưa nhập tên kênh"
                    st.markdown(
                        f"<div style='background:#262730;border:1px solid rgba(151,166,195,0.22);"
                        f"border-radius:10px;padding:0 14px;height:{ntfy_status_box_height_px}px;"
                        f"display:flex;align-items:center;"
                        f"font-size:0.84rem;color:#ffffff;font-weight:500;box-sizing:border-box;'>{label}</div>",
                        unsafe_allow_html=True
                    )
                with col_z4:
                    # Badge trạng thái kéo dài tích hợp vào label
                    _nguong_kd_hien_tai = int(st.session_state["ntfy_nguong_keo_dai"])
                    if st.session_state.get("ntfy_cam_truoc") == "ngu_gat" and st.session_state.get("ntfy_episode_bat_dau", 0) > 0:
                        _t_kd = int(time.time() - st.session_state["ntfy_episode_bat_dau"])
                        if _t_kd >= _nguong_kd_hien_tai:
                            _badge_kd = (f"<span style='background:rgba(200,30,30,0.50);color:#ff8080;"
                                            f"padding:1px 9px;border-radius:10px;font-weight:700;"
                                            f"font-size:0.78rem;white-space:nowrap;'>🔴 {_t_kd}s/{_nguong_kd_hien_tai}s</span>")
                        else:
                            _badge_kd = (f"<span style='background:rgba(200,100,0,0.45);color:#ffb347;"
                                            f"padding:1px 9px;border-radius:10px;font-weight:700;"
                                            f"font-size:0.78rem;white-space:nowrap;'>🟠 {_t_kd}s/{_nguong_kd_hien_tai}s</span>")
                    else:
                        _badge_kd = (f"<span style='background:rgba(30,120,60,0.40);color:#81c784;"
                                        f"padding:1px 9px;border-radius:10px;font-weight:700;"
                                        f"font-size:0.78rem;white-space:nowrap;'>🟢 Không ngủ kéo dài</span>")
                    st.markdown(
                        f"<div style='font-size:0.84rem;font-weight:600;color:#c8c8c8;"
                        f"margin-bottom:4px;display:flex;align-items:center;gap:8px;flex-wrap:wrap;'>"
                        f"🚫 Gửi ngay nếu ngủ liên tục quá (giây)&nbsp;{_badge_kd}</div>",
                        unsafe_allow_html=True
                    )
                    nguong_keo_dai = st.number_input(
                        "nguong_keo_dai_hidden",
                        min_value=int(st.session_state.get("ngu_gat_giay_nguong", 2.0)),
                        max_value=300,
                        value=max(prev_nguong_keo_dai, int(st.session_state.get("ngu_gat_giay_nguong", 2.0))),
                        step=5,
                        label_visibility="collapsed",
                        key="ntfy_nguong_keo_dai_input",
                        help=(
                            "Phải ≥ ngưỡng nhắm mắt (đang đặt ở phần Phát Hiện Ngủ Gật phía trên). "
                            "Dù chỉ ngủ lần đầu, nếu không tỉnh lại sau X giây này vẫn gửi tự động. "
                            "Ví dụ ngưỡng mắt = 2s, đặt 30s → gửi khi tài xế ngủ liên tục ≥30 giây."
                        )
                    )
                    st.session_state["ntfy_nguong_keo_dai"] = int(nguong_keo_dai)

                    # Lưu config xuống file mỗi khi thay đổi để giữ sau khi khởi động lại
                    st.session_state["ntfy_bat_thong_bao"] = ntfy_bat
                    st.session_state["ntfy_topic"] = ntfy_topic
                    st.session_state["ntfy_nguong_lan"] = int(nguong_lan)

                    if (ntfy_bat != prev_ntfy_bat
                            or ntfy_topic != prev_ntfy_topic
                            or int(nguong_lan) != prev_nguong_lan
                            or int(nguong_keo_dai) != prev_nguong_keo_dai):
                        _save_ntfy_config(ntfy_bat, ntfy_topic, int(nguong_lan), int(nguong_keo_dai))

                st.divider()
                col_zt2, col_zt3 = st.columns([1, 1])
                with col_zt2:
                    if st.button("📤 Gửi thử", use_container_width=True,
                                 disabled=not ntfy_topic,
                                 help="Kiểm tra người thân có nhận được không."):
                        with st.spinner("Đang gửi..."):
                            ok = gui_thong_bao_ntfy(
                                ntfy_topic,
                                f"Test kết nối thành công!\nAI giám sát sẽ tự gửi cảnh báo khi cần.\n"
                                f"Thời gian: {time.strftime('%H:%M:%S %d/%m/%Y')}",
                                tieu_de="✅ Kiểm tra kết nối"
                            )
                        if ok:
                            st.success("✅ Da gui thu thanh cong!")
                        else:
                            st.error("Khong the gui thong bao. Vui long kiem tra ket noi va ten kenh.")
                with col_zt3:
                    if st.button("📖 Hướng dẫn cài app thông báo", use_container_width=True,
                                 help="Xem hướng dẫn từng bước cài app ntfy trên điện thoại người thân."):
                        huong_dan_ntfy()

        # ── SECTION 5: KHOI PHUC MAC DINH ───────────────────────────
        st.markdown("""
            <div class="reset-zone-card">
                <div class="reset-zone-left">
                    <div class="reset-zone-icon">🔄</div>
                    <div class="reset-zone-body">
                        <div class="reset-zone-title">Khôi Phục Mặc Định</div>
                        <div class="reset-zone-sub">Đưa tất cả tuỳ chỉnh về thông số ban đầu của hệ thống</div>
                        <div class="reset-zone-tags">
                            <span class="reset-tag">🎯 Ngưỡng phát hiện</span>
                            <span class="reset-tag">🔊 Âm lượng &amp; Giọng đọc</span>
                            <span class="reset-tag">🔔 Thông báo điện thoại</span>
                            <span class="reset-tag">⏱️ Bộ đếm sự kiện</span>
                        </div>
                    </div>
                </div>
            </div>
        """, unsafe_allow_html=True)

        col_warn, col_btn = st.columns([2, 1])
        with col_warn:
            st.warning("⚠️ Hành động này sẽ xoá **toàn bộ** cài đặt bạn đã tuỳ chỉnh và không thể hoàn tác.", icon=None)
        with col_btn:
            st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)
            if st.button("🔄 Khôi phục ngay", use_container_width=True, type="primary", key="btn_reset_mac_dinh"):
                st.session_state["ngu_gat_giay_nguong"] = 2.0
                st.session_state["am_luong_ai"] = 80
                st.session_state["giong_viet"] = "com.vn"
                st.session_state["toc_do_cham"] = False
                st.session_state["bat_tieng_bip"] = True
                st.session_state["ntfy_bat_thong_bao"] = False
                st.session_state["ntfy_topic"] = ""
                st.session_state["ntfy_nguong_lan"] = 3
                st.session_state["ntfy_nguong_keo_dai"] = 30
                st.session_state["ntfy_lan_gui_cuoi"] = 0.0
                st.session_state["ntfy_lan_gui_cuoi_lt"] = 0.0
                st.session_state["ntfy_lan_gui_cuoi_kd"] = 0.0
                st.session_state["ntfy_dem_lien_tiep"] = 0
                st.session_state["ntfy_cam_truoc"] = "binh_thuong"
                st.session_state["ntfy_tinh_tu"] = 0.0
                st.session_state["ntfy_episode_bat_dau"] = 0.0
                st.session_state["ntfy_da_gui_keo_dai"] = False
                _save_ntfy_config(False, "", 3, 30)
                st.toast("✅ Đã khôi phục về cài đặt mặc định!", icon="✅")
                st.rerun()

    # ================= GIAO DIỆN QUẢN LÝ =================
    elif menu_selection == "📊 Trạm Quản Lý (Thống Kê)":
        # ── HERO HEADER ─────────────────────────────────────────────
        st.markdown("""
            <div class="stats-hero animate-fade-up">
                <div class="stats-hero-icon">📊</div>
                <div class="stats-hero-text">
                    <h1 class="stats-hero-title">Kho Dữ Liệu Lịch Sử</h1>
                    <p class="stats-hero-sub">Phân tích hành vi · Báo cáo vi phạm · Truy xuất bằng chứng đối chiếu</p>
                </div>
            </div>
        """, unsafe_allow_html=True)

        # ── CURRENT ASSESSMENT AREA ──────────────────────────────────
        st.markdown('<div class="animate-fade-up delay-1">', unsafe_allow_html=True)
        st.markdown(
            "<div class='stats-section-title'><span class='stats-icon'>🔔</span><span>Đánh Giá Tiến Trình Hiện Tại / Vừa Kết Thúc</span></div>",
            unsafe_allow_html=True,
        )

        def _lay_tom_tat_phien_gan_nhat():
            conn_tmp = ql.get_connection()
            if not conn_tmp: return None
            try:
                query_tom_tat = """
                    SELECT TOP 1
                        P.id, P.thoi_gian_bat_dau, P.thoi_gian_ket_thuc,
                        ISNULL(SUM(CASE WHEN N.loai_su_kien = 'NguGat' THEN 1 ELSE 0 END), 0) AS so_ngu_gat,
                        ISNULL(SUM(CASE WHEN N.loai_su_kien = 'Ngap' THEN 1 ELSE 0 END), 0) AS so_ngap
                    FROM PhienQuay P
                    LEFT JOIN NhatKy N ON N.phien_quay_id = P.id
                    GROUP BY P.id, P.thoi_gian_bat_dau, P.thoi_gian_ket_thuc
                    ORDER BY P.id DESC
                """
                df_tom_tat = pd.read_sql(query_tom_tat, conn_tmp)
                return df_tom_tat.iloc[0] if not df_tom_tat.empty else None
            except: return None
            finally: conn_tmp.close()

        ngu_gat_cu = st.session_state.get("dem_ngu_gat", 0)
        ngap_cu = st.session_state.get("dem_ngap", 0)
        if ngu_gat_cu == 0 and ngap_cu == 0:
            p_gan_nhat = _lay_tom_tat_phien_gan_nhat()
            if p_gan_nhat is not None:
                ngu_gat_cu, ngap_cu = int(p_gan_nhat["so_ngu_gat"]), int(p_gan_nhat["so_ngap"])
        
        if ngu_gat_cu == 0 and ngap_cu == 0:
            alert_html = (
                "<div class='current-assessment-box'>"
                "<div class='stats-alert stats-alert-safe'>"
                "<span class='sa-icon'>🛡️</span>"
                "<span><b>An toàn tuyệt đối:</b> Bạn đang duy trì sự tập trung rất tốt. Không có vi phạm nào được ghi nhận.</span>"
                "</div></div>"
            )
        else:
            level = "⚠️ Cảnh báo trung bình" if ngu_gat_cu < 3 else "🚨 Nguy hiểm cao"
            alert_html = (
                f"<div class='current-assessment-box'>"
                f"<div class='stats-alert stats-alert-danger'>"
                f"<span class='sa-icon'>🚨</span>"
                f"<span><b>{level}:</b> Tiến trình này ghi nhận bạn đã <b>Ngủ gật {ngu_gat_cu} lần</b>"
                f" và <b>Ngáp {ngap_cu} lần</b>. Khuyến nghị nghỉ ngơi trước khi tiếp tục.</span>"
                f"</div></div>"
            )
        st.markdown(alert_html, unsafe_allow_html=True)
        st.markdown('</div>', unsafe_allow_html=True)

        conn = ql.get_connection()
        if conn:
            try:
                query = """
                    SELECT TOP 1000 
                        N.thoi_gian as 'Thời Gian', N.loai_su_kien as 'Sự Kiện', N.muc_do as 'Mức Độ',
                        N.phien_quay_id as 'phien_quay_id', P.tep_video as 'Video'
                    FROM NhatKy N
                    LEFT JOIN PhienQuay P ON N.phien_quay_id = P.id 
                    ORDER BY N.thoi_gian DESC
                """
                df = pd.read_sql(query, conn)
                if df.empty:
                    st.info("Chưa có dữ liệu vi phạm. Hãy bắt đầu một phiên lái xe để ghi log.")
                else:
                    from datetime import datetime
                    import datetime as dt_mod

                    # ── FILTER HEADER ────────────────────────────────────────
                    st.markdown('<div class="animate-fade-up delay-2">', unsafe_allow_html=True)
                    st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)
                    col_t, col_f, col_b = st.columns([2.6, 1.2, 0.8])
                    with col_t:
                        st.markdown(
                            f"<div class='stats-section-title'><span class='stats-icon'>📌</span>"
                            f"<span>Báo Cáo Tổng Quan — <span style='color:#38bdf8'>{datetime.now().strftime('%d/%m/%Y')}</span></span></div>",
                            unsafe_allow_html=True,
                        )
                    with col_f:
                        ngay_chon = st.date_input("Lọc", value=datetime.now().date(), label_visibility="collapsed")
                    with col_b:
                        if st.button("🔄 Làm mới", use_container_width=True):
                            st.rerun()

                    # ── COMPUTE KPI ───────────────────────────────────────────
                    df['Ngay'] = pd.to_datetime(df['Thời Gian']).dt.date
                    df_loc = df[df['Ngay'] == ngay_chon]
                    t_so   = len(df_loc)
                    s_ngu  = len(df_loc[df_loc['Sự Kiện'] == 'NguGat'])
                    s_ngap = len(df_loc[df_loc['Sự Kiện'] == 'Ngap'])
                    ty_le_an_toan = round((1 - s_ngu / max(t_so, 1)) * 100) if t_so > 0 else 100

                    hom_qua   = ngay_chon - dt_mod.timedelta(days=1)
                    df_hq     = df[df['Ngay'] == hom_qua]
                    delta_ngu  = s_ngu  - len(df_hq[df_hq['Sự Kiện'] == 'NguGat'])
                    delta_ngap = s_ngap - len(df_hq[df_hq['Sự Kiện'] == 'Ngap'])

                    def _delta_badge(d):
                        if d == 0:   return "<span class='kstat-delta neutral'>→ 0 so hôm qua</span>"
                        arrow = "▲" if d > 0 else "▼"
                        cls   = "bad" if d > 0 else "good"
                        return f"<span class='kstat-delta {cls}'>{arrow} {abs(d)} so hôm qua</span>"

                    # ── KPI CARDS 4-column ────────────────────────────────────
                    kc1, kc2, kc3, kc4 = st.columns(4)
                    with kc1:
                        st.markdown(f"""
                        <div class="kstat-card kstat-blue animate-scale-in delay-1">
                            <div class="kstat-icon">📊</div>
                            <div class="kstat-label">Tổng Cảnh Báo</div>
                            <div class="kstat-value">{t_so}</div>
                            <div class="kstat-sub">Ngày {ngay_chon.strftime('%d/%m')}</div>
                        </div>""", unsafe_allow_html=True)
                    with kc2:
                        st.markdown(f"""
                        <div class="kstat-card kstat-red animate-scale-in delay-2">
                            <div class="kstat-icon">😴</div>
                            <div class="kstat-label">Vi Phạm Ngủ Gật</div>
                            <div class="kstat-value">{s_ngu}</div>
                            {_delta_badge(delta_ngu)}
                        </div>""", unsafe_allow_html=True)
                    with kc3:
                        st.markdown(f"""
                        <div class="kstat-card kstat-amber animate-scale-in delay-3">
                            <div class="kstat-icon">🥱</div>
                            <div class="kstat-label">Dấu Hiệu Ngáp</div>
                            <div class="kstat-value">{s_ngap}</div>
                            {_delta_badge(delta_ngap)}
                        </div>""", unsafe_allow_html=True)
                    with kc4:
                        safe_color = "#4ade80" if ty_le_an_toan >= 80 else ("#fbbf24" if ty_le_an_toan >= 50 else "#f87171")
                        st.markdown(f"""
                        <div class="kstat-card kstat-green animate-scale-in delay-4">
                            <div class="kstat-icon">🛡️</div>
                            <div class="kstat-label">Tỷ Lệ An Toàn</div>
                            <div class="kstat-value" style="color:{safe_color}">{ty_le_an_toan}%</div>
                            <div class="kstat-sub">Dựa trên ngủ gật</div>
                        </div>""", unsafe_allow_html=True)
                    st.markdown('</div>', unsafe_allow_html=True)

                    # ── DATA VISUALIZATION ──────────────────────────────────
                    st.markdown('<div class="animate-fade-up delay-3" style="margin-top:18px">', unsafe_allow_html=True)
                    col_data, col_video = st.columns([1.1, 0.9], gap="medium")

                    with col_data:
                        tab_bieu_do, tab_nhiet, tab_bang = st.tabs(["📈 Biểu Đồ Theo Giờ", "🗓️ Lịch Sử 7 Ngày", "📋 Nhật Ký Chi Tiết"])

                        with tab_bieu_do:
                            if t_so > 0:
                                df_c = df_loc.copy()
                                df_c['_gio'] = pd.to_datetime(df_c['Thời Gian']).dt.hour

                                # Chỉ hiển thị các giờ có hoạt động ± 1 giờ (gọk gàng, không rỗng)
                                active_h = sorted(df_c['_gio'].unique())
                                h_range = list(range(max(0, min(active_h) - 1), min(24, max(active_h) + 2)))
                                h_labels = [f"{h:02d}:00" for h in h_range]
                                ng_h  = [len(df_c[(df_c['_gio'] == h) & (df_c['Sự Kiện'] == 'NguGat')]) for h in h_range]
                                ngp_h = [len(df_c[(df_c['_gio'] == h) & (df_c['Sự Kiện'] == 'Ngap'  )]) for h in h_range]
                                total_h = [a + b for a, b in zip(ng_h, ngp_h)]

                                fig = go.Figure()

                                # Đường Ngủ Gật
                                fig.add_trace(go.Scatter(
                                    x=h_labels, y=ng_h,
                                    name='Ngủ Gật',
                                    mode='lines+markers',
                                    line=dict(color='#f87171', width=2.8, shape='spline'),
                                    marker=dict(
                                        size=[11 if v == max(ng_h) and v > 0 else 7 for v in ng_h],
                                        color=['#ef4444' if v == max(ng_h) and v > 0 else '#f87171' for v in ng_h],
                                        symbol=['star' if v == max(ng_h) and v > 0 else 'circle' for v in ng_h],
                                        line=dict(color='white', width=1.5),
                                    ),
                                    fill='tozeroy',
                                    fillcolor='rgba(248,113,113,0.12)',
                                    hovertemplate='<b>%{x}</b><br>Ngủ gật: <b>%{y} lần</b><extra></extra>',
                                ))

                                # Đường Ngáp
                                fig.add_trace(go.Scatter(
                                    x=h_labels, y=ngp_h,
                                    name='Ngáp',
                                    mode='lines+markers',
                                    line=dict(color='#fbbf24', width=2.5, shape='spline'),
                                    marker=dict(
                                        size=[9 if v == max(ngp_h) and v > 0 else 6 for v in ngp_h],
                                        color=['#f59e0b' if v == max(ngp_h) and v > 0 else '#fbbf24' for v in ngp_h],
                                        symbol='diamond',
                                        line=dict(color='white', width=1),
                                    ),
                                    fill='tozeroy',
                                    fillcolor='rgba(251,191,36,0.07)',
                                    hovertemplate='<b>%{x}</b><br>Ngáp: <b>%{y} lần</b><extra></extra>',
                                ))

                                # Đường tổng (đứt đoạn mờ hơn)
                                fig.add_trace(go.Scatter(
                                    x=h_labels, y=total_h,
                                    name='Tổng',
                                    mode='lines+markers',
                                    line=dict(color='rgba(56,189,248,0.9)', width=2, shape='spline', dash='dot'),
                                    marker=dict(size=5, color='#38bdf8', symbol='circle',
                                               line=dict(color='white', width=1)),
                                    hovertemplate='<b>%{x}</b><br>Tổng: <b>%{y}</b><extra></extra>',
                                ))


                                # Đường tham chiếu trung bình
                                if len(total_h) > 0:
                                    avg_val = sum(total_h) / max(len([v for v in total_h if v > 0]), 1)
                                    if avg_val > 0:
                                        fig.add_hline(
                                            y=avg_val,
                                            line_dash='dash',
                                            line_color='rgba(148,163,184,0.4)',
                                            line_width=1.5,
                                            annotation_text=f'TB: {avg_val:.1f}',
                                            annotation_position='top right',
                                            annotation_font=dict(color='#64748b', size=10),
                                        )

                                # Đỉnh giờ nguy hiểm
                                peak_h_idx = ng_h.index(max(ng_h)) if max(ng_h) > 0 else None
                                if peak_h_idx is not None and ng_h[peak_h_idx] > 0:
                                    fig.add_annotation(
                                        x=h_labels[peak_h_idx],
                                        y=ng_h[peak_h_idx] + ngp_h[peak_h_idx],
                                        text=f'🚨 Đỉnh',
                                        showarrow=True,
                                        arrowhead=2,
                                        arrowcolor='#f87171',
                                        arrowsize=1.2,
                                        arrowwidth=1.5,
                                        ax=0, ay=-28,
                                        font=dict(color='#f87171', size=10, family='Inter'),
                                        bgcolor='rgba(239,68,68,0.12)',
                                        bordercolor='rgba(248,113,113,0.4)',
                                        borderwidth=1,
                                        borderpad=3,
                                    )

                                fig.update_layout(
                                    paper_bgcolor='rgba(0,0,0,0)',
                                    plot_bgcolor='rgba(15,23,42,0.35)',
                                    font=dict(color='#94a3b8', size=11, family='Inter, sans-serif'),
                                    height=320,
                                    margin=dict(l=8, r=8, t=36, b=8),
                                    legend=dict(
                                        orientation='h', y=1.10, x=0,
                                        font=dict(size=10),
                                        bgcolor='rgba(0,0,0,0)',
                                        borderwidth=0,
                                    ),
                                    xaxis=dict(
                                        gridcolor='rgba(255,255,255,0.04)',
                                        zeroline=False,
                                        tickfont=dict(size=9.5, color='#64748b'),
                                        showline=True,
                                        linecolor='rgba(255,255,255,0.08)',
                                    ),
                                    yaxis=dict(
                                        gridcolor='rgba(255,255,255,0.06)',
                                        zeroline=False,
                                        tickformat='d',
                                        tickfont=dict(size=9.5, color='#64748b'),
                                        title=dict(text='Số lần', font=dict(size=10, color='#475569')),
                                    ),
                                    bargap=0.25,
                                    hoverlabel=dict(
                                        bgcolor='rgba(15,23,42,0.92)',
                                        bordercolor='rgba(255,255,255,0.15)',
                                        font=dict(color='#f1f5f9', size=12),
                                    ),
                                )
                                st.plotly_chart(fig, use_container_width=True, config={'displaylogo': False})

                                peak_h = h_range[ng_h.index(max(ng_h))] if max(ng_h) > 0 else None
                                c_ins1, c_ins2 = st.columns(2)
                                with c_ins1:
                                    st.markdown(
                                        f"<div class='stats-insight'>⚡ Giờ nguy hiểm nhất: "
                                        f"<b>{peak_h:02d}:00–{peak_h:02d}:59</b> — <b>{max(ng_h)}</b> lần ngủ gật</div>"
                                        if peak_h is not None else
                                        "<div class='stats-insight'>✅ Không có giờ nguy hiểm nổi bật</div>",
                                        unsafe_allow_html=True)
                                with c_ins2:
                                    hour_worst = [h for h, v in zip(h_range, total_h) if v == max(total_h)]
                                    st.markdown(
                                        f"<div class='stats-insight'>📊 Tổng cao nhất: <b>{max(total_h)}</b> cảnh báo lúc <b>{hour_worst[0]:02d}:00</b></div>"
                                        if max(total_h) > 0 else
                                        "<div class='stats-insight'>💤 Không có cảnh báo nào trong ngày</div>",
                                        unsafe_allow_html=True)
                            else:
                                st.markdown("<div class='stats-empty'>📭 Không có dữ liệu cho ngày đã chọn</div>", unsafe_allow_html=True)

                        with tab_nhiet:
                            days7   = [(ngay_chon - dt_mod.timedelta(days=i)) for i in range(6,-1,-1)]
                            ng7, ngp7 = [], []
                            for d in days7:
                                df_d7 = df[df['Ngay'] == d]
                                ng7.append(len(df_d7[df_d7['Sự Kiện'] == 'NguGat']))
                                ngp7.append(len(df_d7[df_d7['Sự Kiện'] == 'Ngap']))
                            day_labels = [d.strftime('%m/%d') for d in days7]
                            total7     = [a + b for a, b in zip(ng7, ngp7)]

                            fig7 = go.Figure()

                            # Vùng nền an toàn (0 cảnh báo)
                            fig7.add_hrect(
                                y0=0, y1=1,
                                fillcolor='rgba(74, 222, 128, 0.05)',
                                line_width=0,
                                annotation_text="An toàn",
                                annotation_position="top left",
                                annotation_font=dict(color='#4ade80', size=9),
                            )

                            # Trace Ngủ Gật với filled gradient
                            fig7.add_trace(go.Scatter(
                                x=day_labels, y=ng7,
                                name='Ngủ Gật',
                                mode='lines+markers',
                                line=dict(color='#f87171', width=3, shape='spline'),
                                marker=dict(
                                    size=[10 if v == max(ng7) else 7 for v in ng7],
                                    color=['#ef4444' if v == max(ng7) else '#f87171' for v in ng7],
                                    symbol=['star' if v == max(ng7) else 'circle' for v in ng7],
                                    line=dict(color='white', width=1.5),
                                ),
                                fill='tozeroy',
                                fillcolor='rgba(248,113,113,0.10)',
                                hovertemplate='<b>%{x}</b><br>Ngủ gật: <b>%{y} lần</b><extra></extra>',
                            ))

                            # Trace Ngáp
                            fig7.add_trace(go.Scatter(
                                x=day_labels, y=ngp7,
                                name='Ngáp',
                                mode='lines+markers',
                                line=dict(color='#fbbf24', width=2.5, shape='spline'),
                                marker=dict(
                                    size=[9 if v == max(ngp7) else 6 for v in ngp7],
                                    color=['#f59e0b' if v == max(ngp7) else '#fbbf24' for v in ngp7],
                                    symbol='diamond',
                                    line=dict(color='white', width=1),
                                ),
                                fill='tozeroy',
                                fillcolor='rgba(251,191,36,0.06)',
                                hovertemplate='<b>%{x}</b><br>Ngáp: <b>%{y} lần</b><extra></extra>',
                            ))

                            # Annotation đỉnh max ngủ gật trong tuần
                            if max(ng7) > 0:
                                peak_day_idx7 = ng7.index(max(ng7))
                                fig7.add_annotation(
                                    x=day_labels[peak_day_idx7], y=ng7[peak_day_idx7],
                                    text=f'Max: {max(ng7)}',
                                    showarrow=True,
                                    arrowhead=2,
                                    arrowcolor='#f87171',
                                    arrowsize=1.1,
                                    arrowwidth=1.5,
                                    ax=20, ay=-30,
                                    font=dict(color='#f87171', size=10, family='Inter'),
                                    bgcolor='rgba(239,68,68,0.12)',
                                    bordercolor='rgba(248,113,113,0.35)',
                                    borderwidth=1,
                                    borderpad=3,
                                )

                            # Cài đặt layout
                            fig7.update_layout(
                                paper_bgcolor='rgba(0,0,0,0)',
                                plot_bgcolor='rgba(15,23,42,0.35)',
                                font=dict(color='#94a3b8', size=11, family='Inter, sans-serif'),
                                height=320,
                                margin=dict(l=8, r=8, t=36, b=8),
                                legend=dict(
                                    orientation='h', y=1.10, x=0,
                                    font=dict(size=10),
                                    bgcolor='rgba(0,0,0,0)',
                                ),
                                xaxis=dict(
                                    gridcolor='rgba(255,255,255,0.04)',
                                    zeroline=False,
                                    tickfont=dict(size=10, color='#64748b'),
                                    showline=True,
                                    linecolor='rgba(255,255,255,0.08)',
                                ),
                                yaxis=dict(
                                    gridcolor='rgba(255,255,255,0.06)',
                                    zeroline=False,
                                    tickformat='d',
                                    tickfont=dict(size=9.5, color='#64748b'),
                                    title=dict(text='Số lần', font=dict(size=10, color='#475569')),
                                    rangemode='tozero',
                                ),
                                hoverlabel=dict(
                                    bgcolor='rgba(15,23,42,0.92)',
                                    bordercolor='rgba(255,255,255,0.15)',
                                    font=dict(color='#f1f5f9', size=12),
                                ),
                            )
                            st.plotly_chart(fig7, use_container_width=True, config={'displaylogo': False})

                            # Insight 2 cột
                            tong_7 = sum(ng7) + sum(ngp7)
                            ngay_an_toan = sum(1 for v in total7 if v == 0)
                            c7_1, c7_2 = st.columns(2)
                            with c7_1:
                                st.markdown(
                                    f"<div class='stats-insight'>📅 7 ngày: <b>{sum(ng7)}</b> ngủ gật · "
                                    f"<b>{sum(ngp7)}</b> ngáp — Tổng <b>{tong_7}</b></div>",
                                    unsafe_allow_html=True)
                            with c7_2:
                                st.markdown(
                                    f"<div class='stats-insight'>🛡️ Ngày an toàn: <b>{ngay_an_toan}/7</b> "
                                    f"— Tỷ lệ <b>{round(ngay_an_toan/7*100)}%</b></div>",
                                    unsafe_allow_html=True)

                        with tab_bang:
                            if df_loc.empty:
                                st.markdown("<div class='stats-empty'>📭 Không có nhật ký cho ngày đã chọn</div>", unsafe_allow_html=True)
                            else:
                                # Nhóm log theo phiên quay (phien_quay_id)
                                df_d = df_loc[['Thời Gian', 'Sự Kiện', 'Mức Độ', 'phien_quay_id']].copy()
                                df_d['Thời Gian'] = pd.to_datetime(df_d['Thời Gian']).dt.strftime('%H:%M:%S')

                                # Bảng màu cố định cho từng phiên (lặp vòng nếu nhiều phiên)
                                _SESSION_COLORS = [
                                    ("#3b82f6", "#1d4ed8", "🔵"),  # xanh dương
                                    ("#a855f7", "#7e22ce", "🟣"),  # tím
                                    ("#10b981", "#065f46", "🟢"),  # xanh lá
                                    ("#f97316", "#c2410c", "🟠"),  # cam
                                    ("#ec4899", "#9d174d", "🩷"),  # hồng
                                    ("#06b6d4", "#0e7490", "🔷"),  # cyan
                                    ("#eab308", "#713f12", "🟡"),  # vàng
                                ]

                                unique_sessions = df_d['phien_quay_id'].dropna().unique()
                                # Gán màu cho từng phiên
                                session_color_map = {}
                                for si, sid in enumerate(unique_sessions):
                                    session_color_map[sid] = _SESSION_COLORS[si % len(_SESSION_COLORS)]

                                log_html_parts = []
                                log_html_parts.append("""
                                <style>
                                .log-session-header {
                                    display:flex; align-items:center; gap:8px;
                                    padding:7px 12px; border-radius:8px 8px 0 0;
                                    font-size:0.82rem; font-weight:700; letter-spacing:0.03em;
                                    margin-top:10px;
                                }
                                .log-table { width:100%; border-collapse:collapse; margin-bottom:0; }
                                .log-table thead tr th {
                                    background:rgba(255,255,255,0.04);
                                    font-size:0.75rem; color:#94a3b8;
                                    padding:5px 10px; text-align:left;
                                    font-weight:600; letter-spacing:0.05em;
                                    border-bottom:1px solid rgba(255,255,255,0.07);
                                }
                                .log-table tbody tr { border-bottom:1px solid rgba(255,255,255,0.04); }
                                .log-table tbody tr:hover { background:rgba(255,255,255,0.035); }
                                .log-table tbody td { padding:5px 10px; font-size:0.82rem; color:#e2e8f0; }
                                .log-ev-nugat {
                                    display:inline-flex; align-items:center; gap:5px;
                                    background:rgba(239,68,68,0.18); color:#f87171;
                                    font-weight:700; padding:2px 9px; border-radius:20px;
                                    font-size:0.78rem; border:1px solid rgba(248,113,113,0.35);
                                }
                                .log-ev-ngap {
                                    display:inline-flex; align-items:center; gap:5px;
                                    background:rgba(251,191,36,0.18); color:#fbbf24;
                                    font-weight:700; padding:2px 9px; border-radius:20px;
                                    font-size:0.78rem; border:1px solid rgba(251,191,36,0.35);
                                }
                                .log-block {
                                    border-radius:8px; overflow:hidden;
                                    border:1px solid rgba(255,255,255,0.08);
                                    margin-bottom:6px;
                                }
                                .log-muc-do { color:#64748b; font-size:0.78rem; }
                                </style>
                                """)

                                for sid in unique_sessions:
                                    df_s = df_d[df_d['phien_quay_id'] == sid].reset_index(drop=True)
                                    accent, dark, icon = session_color_map[sid]
                                    so_ngu = len(df_s[df_s['Sự Kiện'] == 'NguGat'])
                                    so_ngap = len(df_s[df_s['Sự Kiện'] == 'Ngap'])
                                    t_dau = df_s['Thời Gian'].iloc[-1] if len(df_s) else "?"
                                    t_cuoi = df_s['Thời Gian'].iloc[0] if len(df_s) else "?"

                                    header = (
                                        f"<div class='log-session-header' style='background:linear-gradient(90deg,{dark}88,{dark}22);border-left:3px solid {accent};'>"
                                        f"<span style='font-size:1rem'>{icon}</span>"
                                        f"<span style='color:{accent}'>Tiến Trình #{int(sid)}</span>"
                                        f"<span style='color:#94a3b8;font-weight:400'>|</span>"
                                        f"<span style='color:#cbd5e1;font-weight:500'>{t_dau} → {t_cuoi}</span>"
                                        f"<span style='margin-left:auto;display:flex;gap:6px'>"
                                        f"<span style='background:rgba(239,68,68,0.2);color:#f87171;border-radius:12px;padding:1px 8px;font-size:0.73rem'>😴 {so_ngu} ngủ gật</span>"
                                        f"<span style='background:rgba(251,191,36,0.2);color:#fbbf24;border-radius:12px;padding:1px 8px;font-size:0.73rem'>🥱 {so_ngap} ngáp</span>"
                                        f"</span></div>"
                                    )

                                    rows = ""
                                    for _, row in df_s.iterrows():
                                        ev = row['Sự Kiện']
                                        if ev == 'NguGat':
                                            ev_html = "<span class='log-ev-nugat'>😴 Ngủ Gật</span>"
                                        elif ev == 'Ngap':
                                            ev_html = "<span class='log-ev-ngap'>🥱 Ngáp</span>"
                                        else:
                                            ev_html = f"<span style='color:#94a3b8'>{ev}</span>"
                                        md_val = f"{float(row['Mức Độ']):.3f}" if row['Mức Độ'] is not None else "—"
                                        rows += (
                                            f"<tr>"
                                            f"<td style='color:#94a3b8;font-size:0.75rem;width:32px'>{_}</td>"
                                            f"<td><code style='font-size:0.8rem;color:#cbd5e1;background:rgba(255,255,255,0.05);padding:1px 6px;border-radius:4px'>{row['Thời Gian']}</code></td>"
                                            f"<td>{ev_html}</td>"
                                            f"<td class='log-muc-do'>{md_val}</td>"
                                            f"</tr>"
                                        )

                                    table = (
                                        "<table class='log-table'>"
                                        "<thead><tr><th>#</th><th>Thời Gian</th><th>Sự Kiện</th><th>Mức Độ</th></tr></thead>"
                                        f"<tbody>{rows}</tbody>"
                                        "</table>"
                                    )
                                    log_html_parts.append(f"<div class='log-block'>{header}{table}</div>")

                                # Bọc tất cả trong scrollable container
                                log_html = (
                                    "<div style='max-height:400px;overflow-y:auto;padding-right:4px'>"
                                    + "".join(log_html_parts)
                                    + "</div>"
                                )
                                st.markdown(log_html, unsafe_allow_html=True)

                    # ── VIDEO / SESSION PANEL ────────────────────────────────
                    with col_video:
                        st.markdown(
                            "<div class='stats-section-title'><span class='stats-icon'>🎞️</span><span>Phát Lại Bằng Chứng</span></div>",
                            unsafe_allow_html=True)
                        try:
                            q_phien = """
                                SELECT P.id, P.thoi_gian_bat_dau, P.thoi_gian_ket_thuc, P.tep_video, COUNT(N.id) AS so_sk
                                FROM PhienQuay P LEFT JOIN NhatKy N ON N.phien_quay_id = P.id
                                WHERE CAST(P.thoi_gian_bat_dau AS DATE) = ?
                                GROUP BY P.id, P.thoi_gian_bat_dau, P.thoi_gian_ket_thuc, P.tep_video
                                ORDER BY P.thoi_gian_bat_dau DESC
                            """
                            conn2 = ql.get_connection()
                            df_p  = pd.read_sql(q_phien, conn2, params=[ngay_chon])
                            conn2.close()
                        except: df_p = pd.DataFrame()

                        if df_p.empty:
                            st.markdown("<div class='stats-empty'>📭 Chưa có phiên lái xe nào trong ngày này</div>", unsafe_allow_html=True)
                        else:
                            def _n_p(r):
                                b  = pd.to_datetime(r["thoi_gian_bat_dau"]).strftime("%H:%M")
                                k  = pd.to_datetime(r["thoi_gian_ket_thuc"]).strftime("%H:%M") if pd.notna(r["thoi_gian_ket_thuc"]) else "..."
                                sk = int(r['so_sk'])
                                icon = "🚨" if sk > 5 else ("⚠️" if sk > 0 else "✅")
                                return f"{icon} #{r['id']} | {b} → {k} | {sk} cảnh báo"
                            p_labels = [_n_p(r) for _, r in df_p.iterrows()]
                            # Thanh tóm tắt nhanh
                            tong_phien  = len(df_p)
                            tong_sk_ngay = int(df_p['so_sk'].sum())
                            st.markdown(f"""
                            <div class="session-summary-bar">
                                <span>📋 <b>{tong_phien}</b> phiên hôm nay</span>
                                <span>🔔 <b>{tong_sk_ngay}</b> tổng cảnh báo</span>
                            </div>""", unsafe_allow_html=True)

                            p_sel = st.selectbox("Chọn phiên để xem chi tiết:", p_labels, index=None, placeholder="Chọn một phiên...")
                            if p_sel:
                                idx    = p_labels.index(p_sel)
                                p_row  = df_p.iloc[idx]
                                v_path = str(p_row["tep_video"]).strip() if pd.notna(p_row["tep_video"]) else ""
                                has_video = v_path and os.path.exists(v_path)
                                bat  = pd.to_datetime(p_row["thoi_gian_bat_dau"]).strftime("%H:%M:%S")
                                ket  = pd.to_datetime(p_row["thoi_gian_ket_thuc"]).strftime("%H:%M:%S") if pd.notna(p_row["thoi_gian_ket_thuc"]) else "Đang chạy"
                                so_sk = int(p_row["so_sk"])
                                risk  = "🔴 Cao" if so_sk > 5 else ("🟡 Trung bình" if so_sk > 0 else "🟢 An toàn")
                                st.markdown(f"""
                                <div class="session-info-card">
                                    <div class="sic-row"><span class="sic-key">🕐 Bắt đầu</span><span class="sic-val">{bat}</span></div>
                                    <div class="sic-row"><span class="sic-key">🏁 Kết thúc</span><span class="sic-val">{ket}</span></div>
                                    <div class="sic-row"><span class="sic-key">🔔 Cảnh báo</span><span class="sic-val">{so_sk} lần</span></div>
                                    <div class="sic-row"><span class="sic-key">⚠️ Mức độ</span><span class="sic-val">{risk}</span></div>
                                    <div class="sic-row"><span class="sic-key">🎬 Video</span><span class="sic-val">{'✅ Sẵn sàng' if has_video else '❌ Không tìm thấy'}</span></div>
                                </div>""", unsafe_allow_html=True)
                                if has_video:
                                    with open(v_path, "rb") as f:
                                        st.video(f.read(), format="video/webm")
                                    st.markdown(
                                        "<div class='stats-insight' style='margin-top:8px'>💡 Sử dụng bằng chứng này để đào tạo và nhắc nhở tài xế.</div>",
                                        unsafe_allow_html=True)
                    st.markdown('</div>', unsafe_allow_html=True)

            except Exception as e: st.error(f"Lỗi truy xuất: {e}")
            finally: conn.close()
        else: st.error("Lỗi kết nối database.")

if __name__ == "__main__":
    main()


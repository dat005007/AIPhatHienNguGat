import cv2
import mediapipe as mp
import math
import time
import threading
import winsound
import numpy as np
import quan_ly_du_lieu as ql

class DrowsinessDetector:
    def __init__(self, phien_id=None):
        self.mp_face_mesh = mp.solutions.face_mesh
        self.face_mesh = self.mp_face_mesh.FaceMesh(
            max_num_faces=1,
            refine_landmarks=True,
            min_detection_confidence=0.5,
            min_tracking_confidence=0.5
        )
        
        self.phien_id = phien_id
        
        self.LEFT_EYE = [263, 387, 385, 362, 380, 373]
        self.RIGHT_EYE = [33, 160, 158, 133, 153, 144]
        self.MOUTH = [78, 81, 13, 311, 308, 402, 14, 178]
        
        self.ear_threshold = 0.25
        self.mar_threshold = 0.55
        
        # 👉 SỬA LỖI 1: Tăng thời gian chịu đựng lên 2.5 giây để chống báo nhầm
        self.eye_time_threshold = 2.0  
        self.yawn_time_threshold = 2.0 
        
        self.eye_closed_start_time = None
        self.yawn_start_time = None
        
        # Biến trạng thái vật lý thực tế
        self.is_drowsy = False
        self.is_yawning = False
        self.last_update_time = time.time()
        
        # ❌ Đã xóa các biến display_until gây xung đột ❌

    def distance(self, p1, p2):
        return math.hypot(p1.x - p2.x, p1.y - p2.y)

#tinh mat nham va tinh ngap
    def calculate_ear(self, landmarks, eye_indices):
        p = [landmarks[i] for i in eye_indices]
        A = self.distance(p[1], p[5])
        B = self.distance(p[2], p[4])
        C = self.distance(p[0], p[3])
        return (A + B) / (2.0 * C) if C != 0 else 0
    def calculate_mar(self, landmarks, mouth_indices):
        p = [landmarks[i] for i in mouth_indices]
        A = self.distance(p[1], p[7])
        B = self.distance(p[2], p[6])
        C = self.distance(p[3], p[5])
        D = self.distance(p[0], p[4]) 
        return (A + B + C) / (2.0 * D) if D != 0 else 0

    def play_alarm(self):
        def beep_loop():
            # Còi chỉ kêu khi mắt đang nhắm (is_drowsy) và camera còn bật
            while self.is_drowsy and (time.time() - self.last_update_time < 1.5):
                winsound.Beep(1000, 400) 
                time.sleep(0.1)          
                
        threading.Thread(target=beep_loop, daemon=True).start()
        
    def apply_clahe(self, frame):
        lab = cv2.cvtColor(frame, cv2.COLOR_BGR2LAB)
        l, a, b = cv2.split(lab)
        clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8,8))
        cl = clahe.apply(l)
        limg = cv2.merge((cl,a,b))
        final = cv2.cvtColor(limg, cv2.COLOR_LAB2BGR)
        return final

    def analyze_frame(self, frame, use_night_mode=False):
        self.last_update_time = time.time() 
        process_frame = frame.copy()
        
        if use_night_mode:
            process_frame = self.apply_clahe(process_frame)

        h, w, _ = process_frame.shape
        rgb_frame = cv2.cvtColor(process_frame, cv2.COLOR_BGR2RGB)
        results = self.face_mesh.process(rgb_frame)
        
        state = {
            "ear": 0, "mar": 0, 
            "drowsy_warning": False, "yawn_warning": False, 
            "face_found": False, "landmarks": None,
            "eye_closed_duration": 0.0
        }

        if results.multi_face_landmarks:
            state["face_found"] = True
            landmarks = results.multi_face_landmarks[0].landmark
            state["landmarks"] = landmarks
            
            left_ear = self.calculate_ear(landmarks, self.LEFT_EYE)
            right_ear = self.calculate_ear(landmarks, self.RIGHT_EYE)
            ear = (left_ear + right_ear) / 2.0
            state["ear"] = ear
            
            mar = self.calculate_mar(landmarks, self.MOUTH)
            state["mar"] = mar

            # ================= LOGIC PHÁT HIỆN NGỦ GẬT (CHỈ PHẢN ÁNH THỰC TẾ 100%) =================
            if ear < self.ear_threshold:
                if self.eye_closed_start_time is None:
                    self.eye_closed_start_time = time.time()
                else:
                    duration = time.time() - self.eye_closed_start_time
                    state["eye_closed_duration"] = duration
                    if duration >= self.eye_time_threshold: # 👉 Phải nhắm mắt quá 2.5s mới phạt!
                        if not self.is_drowsy:
                            self.is_drowsy = True 
                            self.play_alarm()
                            if self.phien_id: ql.ghi_nhat_ky(self.phien_id, "NguGat", round(ear, 3))
            else:
                self.eye_closed_start_time = None
                self.is_drowsy = False 
                state["eye_closed_duration"] = 0.0

            # ================= LOGIC PHÁT HIỆN NGÁP =================
            if mar > self.mar_threshold:
                if self.yawn_start_time is None:
                    self.yawn_start_time = time.time()
                else:
                    duration = time.time() - self.yawn_start_time
                    if duration >= self.yawn_time_threshold:
                        if not self.is_yawning:
                            self.is_yawning = True
                            if self.phien_id: ql.ghi_nhat_ky(self.phien_id, "Ngap", round(mar, 3))
            else:
                self.yawn_start_time = None
                self.is_yawning = False
                
        else:
            self.is_drowsy = False 
            self.is_yawning = False
            self.eye_closed_start_time = None
            self.yawn_start_time = None

        # 👉 SỬA LỖI 2: Đồng bộ trực tiếp với sự thật, nhường việc giữ giao diện cho app chính!
        state["drowsy_warning"] = self.is_drowsy
        state["yawn_warning"] = self.is_yawning

        return state

    def draw_overlay(self, frame, state):
        if state["face_found"]:
            h, w, _ = frame.shape 

            if state["drowsy_warning"]:
                main_color = (0, 0, 255)      
            elif state["yawn_warning"]:
                main_color = (0, 255, 255)    
            else:
                main_color = (0, 255, 0)      
                
            cv2.putText(frame, f"EAR: {state['ear']:.2f}", (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, main_color, 2)
            cv2.putText(frame, f"MAR: {state['mar']:.2f}", (10, 60), cv2.FONT_HERSHEY_SIMPLEX, 0.7, main_color, 2)
            
            if state["drowsy_warning"]:
                cv2.putText(frame, "CANH BAO: NGU GAT!", (80, h - 100), cv2.FONT_HERSHEY_SIMPLEX, 1.5, main_color, 3)
            elif state["yawn_warning"]:
                cv2.putText(frame, "CANH BAO: NGAP!", (125, h - 100), cv2.FONT_HERSHEY_SIMPLEX, 1.5, main_color, 3)
        else:
             cv2.putText(frame, "Khong tim thay khuon mat", (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)
        return frame

if __name__ == "__main__":
    pass
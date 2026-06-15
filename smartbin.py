import time
import threading
import cv2
from PIL import Image, ImageTk
import tkinter as tk
import adafruit_dht
import board
from gpiozero import DistanceSensor
from picamera2 import Picamera2
from ultralytics import YOLO
import os
import glob
import firebase_admin
from firebase_admin import credentials, firestore

# Firebase 키 자동 찾기 (다운로드한 json 파일을 자동으로 인식)
key_files = glob.glob('*firebase-adminsdk*.json')
key_path = "serviceAccountKey.json"
if key_files:
    key_path = key_files[0]
elif os.path.exists("serviceAccountKey.json"):
    key_path = "serviceAccountKey.json"

# Firebase 초기화
db = None
try:
    cred = credentials.Certificate(key_path)
    firebase_admin.initialize_app(cred)
    db = firestore.client()
    print(f"Firebase 초기화 성공 (키 파일: {key_path})")
except Exception as e:
    print(f"\n=======================================================")
    print(f"!!! Firebase 초기화 실패 !!!")
    print(f"Firebase 키 파일({key_path})이 없거나 내용이 잘못되었습니다.")
    print(f"에러 메시지: {e}")
    print(f"=======================================================\n")

# ==========================================
# 0. SSH 환경에서 강제로 디스플레이 지정하기
# ==========================================
if os.environ.get('DISPLAY','') == '':
    print("DISPLAY 변수가 없습니다. 기본 모니터(:0.0)로 강제 지정합니다.")
    os.environ.__setitem__('DISPLAY', ':0.0')

# ==========================================
# 1. 하드웨어 및 모델 초기 설정
# ==========================================

# 초음파 센서 설정 (Trigger: 23, Echo: 24)
sensor = DistanceSensor(echo=24, trigger=23, max_distance=1.0)

# 온습도 센서 설정 (GPIO 4)
dht_device = adafruit_dht.DHT11(board.D4)

# 글로벌 변수로 온습도 값 저장
current_temp = 0.0
current_hum = 0.0

# 카메라 설정 (해상도를 7인치 화면에 맞게 조절)
picam2 = Picamera2()
config = picam2.create_preview_configuration(main={"size": (640, 480)})
picam2.configure(config)
picam2.start()

# YOLO 모델 로드
model_path = 'best.pt'
yolo_model = YOLO(model_path)

# 쓰레기 분류 기준 (페트병, 캔, 종이류)
TRASH_GUIDE = {
    'PLASTIC': ("페트병", "내용물을 비우고 라벨을 제거해주세요."),
    'METAL': ("캔", "내용물을 비우고 찌그러뜨려주세요."),
    'PAPER': ("종이류", "테이프나 비닐을 제거하고 펴서 버려주세요."),
}

# ==========================================
# 2. 온습도 센서 백그라운드 스레드
# ==========================================
def read_dht_sensor():
    global current_temp, current_hum
    while True:
        try:
            # 온습도 센서는 읽기 실패가 잦으므로 예외 처리가 필수
            current_temp = dht_device.temperature
            current_hum = dht_device.humidity
        except RuntimeError as error:
            # 읽기 실패 시 무시하고 넘어감 (DHT 센서 종특)
            pass
        except Exception as error:
            dht_device.exit()
            raise error
        time.sleep(2.0) # 2초 대기 후 다시 측정

# 스레드 시작
dht_thread = threading.Thread(target=read_dht_sensor, daemon=True)
dht_thread.start()

# ==========================================
# 3. GUI 구성 및 메인 루프 (Tkinter)
# ==========================================
class SmartBinApp:
    def __init__(self, window):
        self.window = window
        self.window.title("스마트 분리수거 키오스크")
        # 7인치 화면 해상도에 맞게 설정 (보통 1024x600 또는 800x480)
        self.window.geometry("1024x600")
        self.window.configure(bg="#2C3E50") # 어두운 남색 배경

        self.app_state = "WELCOME" # "WELCOME", "LOGIN", "MAIN", "RESULT"
        self.last_detect_time = 0 # 2.5초 탐지 타이머
        
        # 유저 데이터 추적 변수
        self.current_user = ""
        self.current_points = 0
        self.total_counts = {'PLASTIC': 0, 'METAL': 0, 'PAPER': 0}
        
        # 이번 세션 기록
        self.session_points = 0
        self.session_counts = {'PLASTIC': 0, 'METAL': 0, 'PAPER': 0}

        # --- Welcome 화면 프레임 ---
        self.welcome_frame = tk.Frame(window, bg="#2C3E50")
        self.welcome_frame.pack(fill=tk.BOTH, expand=True)

        self.welcome_label1 = tk.Label(self.welcome_frame, text="안녕하세요.\n스마트 분리수거 시스템입니다.", font=("Helvetica", 48, "bold"), fg="white", bg="#2C3E50", pady=30)
        self.welcome_label1.pack(expand=True, side=tk.TOP, pady=(100, 0))
        
        self.welcome_label2 = tk.Label(self.welcome_frame, text="가까이 다가오시면 분리수거를 시작합니다.", font=("Helvetica", 24), fg="#BDC3C7", bg="#2C3E50")
        self.welcome_label2.pack(expand=True, side=tk.TOP, pady=(0, 100))

        # --- Login 화면 프레임 (숫자 키패드) ---
        self.login_frame = tk.Frame(window, bg="#2C3E50")
        
        self.login_title = tk.Label(self.login_frame, text="호수를 입력해주세요", font=("Helvetica", 36, "bold"), fg="white", bg="#2C3E50")
        self.login_title.pack(pady=(50, 20))
        
        self.login_display = tk.Label(self.login_frame, text="", font=("Helvetica", 48, "bold"), fg="#F1C40F", bg="#34495E", width=10)
        self.login_display.pack(pady=20)
        
        self.keypad_frame = tk.Frame(self.login_frame, bg="#2C3E50")
        self.keypad_frame.pack()
        
        keys = [
            ('1', '2', '3'),
            ('4', '5', '6'),
            ('7', '8', '9'),
            ('초기화', '0', '확인')
        ]
        
        for r, row in enumerate(keys):
            for c, key in enumerate(row):
                btn = tk.Button(self.keypad_frame, text=key, font=("Helvetica", 24, "bold"), width=5, height=2,
                                command=lambda k=key: self.keypad_press(k))
                btn.grid(row=r, column=c, padx=10, pady=10)

        self.btn_cancel = tk.Button(self.login_frame, text="돌아가기", font=("Helvetica", 16), command=self.go_home_from_login)
        self.btn_cancel.pack(side=tk.BOTTOM, pady=30)

        # --- Main 화면 컨테이너 (초기에는 숨김) ---
        self.main_container = tk.Frame(window, bg="#2C3E50")
        
        # 상단 상태 바 (온습도 및 위생 주의)
        self.top_frame = tk.Frame(self.main_container, bg="#34495E", height=80)
        self.top_frame.pack(fill=tk.X)
        
        self.env_frame = tk.Frame(self.top_frame, bg="#34495E")
        self.env_frame.pack(pady=20)
        
        self.env_label = tk.Label(self.env_frame, text="측정 중...", font=("Helvetica", 24, "bold"), fg="white", bg="#34495E")
        self.env_label.pack(side=tk.LEFT)
        
        self.warning_label = tk.Label(self.env_frame, text="", font=("Helvetica", 24, "bold"), fg="#E67E22", bg="#34495E")
        self.warning_label.pack(side=tk.LEFT, padx=20)

        # 메인 프레임 (좌측: 카메라, 우측: 안내 텍스트)
        self.main_frame = tk.Frame(self.main_container, bg="#2C3E50")
        self.main_frame.pack(fill=tk.BOTH, expand=True, padx=20, pady=20)

        # 두 화면의 크기 조절 (Grid 비율 설정)
        self.main_frame.columnconfigure(0, weight=6) # 카메라 비율
        self.main_frame.columnconfigure(1, weight=4) # 텍스트 비율
        self.main_frame.rowconfigure(0, weight=1)

        # 좌측 카메라 영상 레이블
        self.video_label = tk.Label(self.main_frame, bg="black")
        self.video_label.grid(row=0, column=0, sticky="nsew", padx=(0, 10))

        # 우측 상태 및 가이드 레이블
        self.info_frame = tk.Frame(self.main_frame, bg="#2C3E50")
        self.info_frame.grid(row=0, column=1, sticky="nsew", padx=(10, 0))
        
        self.user_info_label = tk.Label(self.info_frame, text="", font=("Helvetica", 20, "bold"), fg="#F1C40F", bg="#2C3E50")
        self.user_info_label.pack(pady=10)

        self.status_label = tk.Label(self.info_frame, text="쓰레기를\n카메라에 가져다 대세요", font=("Helvetica", 26, "bold"), fg="#2ECC71", bg="#2C3E50", wraplength=360)
        self.status_label.pack(expand=True)

        self.guide_label = tk.Label(self.info_frame, text="", font=("Helvetica", 18), fg="white", bg="#2C3E50", wraplength=360)
        self.guide_label.pack(expand=True)

        # 처음으로 대신 '분리수거 완료' 버튼으로 대체
        self.btn_finish = tk.Button(self.info_frame, text="분리수거 완료", font=("Helvetica", 20, "bold"), fg="white", bg="#E74C3C", width=12, command=self.go_to_result)
        self.btn_finish.pack(pady=20)

        # --- Result 화면 프레임 ---
        self.result_frame = tk.Frame(window, bg="#2C3E50")
        
        self.result_title = tk.Label(self.result_frame, text="분리수거 완료", font=("Helvetica", 48, "bold"), fg="white", bg="#2C3E50")
        self.result_title.pack(pady=(20, 10))
        
        self.result_content_frame = tk.Frame(self.result_frame, bg="#2C3E50")
        self.result_content_frame.pack(fill=tk.BOTH, expand=True, padx=40)
        
        # 이번에 버린 쓰레기
        self.session_frame = tk.Frame(self.result_content_frame, bg="#34495E", bd=2, relief=tk.RAISED)
        self.session_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=20)
        
        self.session_title = tk.Label(self.session_frame, text="이번에 버린 쓰레기", font=("Helvetica", 28, "bold"), fg="#2ECC71", bg="#34495E")
        self.session_title.pack(pady=10)
        self.session_stats_label = tk.Label(self.session_frame, text="", font=("Helvetica", 24), fg="white", bg="#34495E")
        self.session_stats_label.pack(pady=10)
        
        # 누적 기록
        self.total_frame = tk.Frame(self.result_content_frame, bg="#34495E", bd=2, relief=tk.RAISED)
        self.total_frame.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True, padx=20)
        
        self.total_title = tk.Label(self.total_frame, text="지금까지 누적 기록", font=("Helvetica", 28, "bold"), fg="#3498DB", bg="#34495E")
        self.total_title.pack(pady=10)
        self.total_stats_label = tk.Label(self.total_frame, text="", font=("Helvetica", 24), fg="white", bg="#34495E")
        self.total_stats_label.pack(pady=10)
        
        self.btn_home_from_result = tk.Button(self.result_frame, text="처음 화면으로", font=("Helvetica", 20, "bold"), width=15, height=2, command=self.go_home_from_result)
        self.btn_home_from_result.pack(pady=10)

        # GUI 루프 시작
        self.update_gui()

    def keypad_press(self, key):
        if key == "초기화":
            self.current_user = ""
        elif key == "확인":
            if self.current_user:
                # 세션 초기화
                self.session_points = 0
                self.session_counts = {'PLASTIC': 0, 'METAL': 0, 'PAPER': 0}
                
                self.login_frame.pack_forget()
                self.main_container.pack(fill=tk.BOTH, expand=True)
                self.app_state = "MAIN"
                self.load_user_data()
                self.reset_state()
        else:
            if len(self.current_user) < 6:
                self.current_user += key
        self.login_display.config(text=self.current_user)

    def go_home_from_login(self):
        self.login_frame.pack_forget()
        self.welcome_frame.pack(fill=tk.BOTH, expand=True)
        self.app_state = "WELCOME"
        
    def go_to_result(self):
        self.main_container.pack_forget()
        self.result_frame.pack(fill=tk.BOTH, expand=True)
        self.app_state = "RESULT"
        
        session_text = (
            f"종이류: {self.session_counts['PAPER']} 개\n"
            f"캔류: {self.session_counts['METAL']} 개\n"
            f"페트병: {self.session_counts['PLASTIC']} 개\n"
            f"-----------------\n"
            f"획득 포인트: +{self.session_points} P"
        )
        self.session_stats_label.config(text=session_text)
        
        total_text = (
            f"총 종이류: {self.total_counts['PAPER']} 개\n"
            f"총 캔류: {self.total_counts['METAL']} 개\n"
            f"총 페트병: {self.total_counts['PLASTIC']} 개\n"
            f"-----------------\n"
            f"현재 보유 포인트: {self.current_points} P"
        )
        self.total_stats_label.config(text=total_text)

    def go_home_from_result(self):
        self.result_frame.pack_forget()
        self.welcome_frame.pack(fill=tk.BOTH, expand=True)
        self.app_state = "WELCOME"

    def load_user_data(self):
        self.current_points = 0
        self.total_counts = {'PLASTIC': 0, 'METAL': 0, 'PAPER': 0}
        if db:
            try:
                doc = db.collection('households').document(self.current_user).get()
                if doc.exists:
                    data = doc.to_dict()
                    self.current_points = data.get('points', 0)
                    self.total_counts['PLASTIC'] = data.get('PLASTIC', 0)
                    self.total_counts['METAL'] = data.get('METAL', 0)
                    self.total_counts['PAPER'] = data.get('PAPER', 0)
            except Exception as e:
                print(f"\n!!! Firebase 조회 에러: {e} !!!\n")
        self.update_point_display()

    def update_point_display(self):
        self.user_info_label.config(text=f"{self.current_user}호 | 포인트: {self.current_points}P")

    def add_points(self, points, trash_type):
        self.current_points += points
        self.session_points += points
        self.total_counts[trash_type] += 1
        self.session_counts[trash_type] += 1
        self.update_point_display()
        
        if db:
            try:
                def push_to_db():
                    try:
                        ref = db.collection('households').document(self.current_user)
                        ref.set({
                            'points': firestore.Increment(points),
                            trash_type: firestore.Increment(1)
                        }, merge=True)
                        print(f"Firebase 업데이트 완료: {trash_type} +1, {points}P")
                    except Exception as inner_e:
                        print(f"\n====================================")
                        print(f"!!! Firebase 전송 에러 발생 !!!")
                        print(f"원인: {inner_e}")
                        print(f"====================================\n")
                
                threading.Thread(target=push_to_db, daemon=True).start()
            except Exception as e:
                print(f"스레드 실행 에러: {e}")

    def update_gui(self):
        distance = sensor.distance

        if self.app_state == "WELCOME":
            if distance < 0.8: # 사람 접근 감지 (0.8m 이내)
                self.app_state = "LOGIN"
                self.welcome_frame.pack_forget()
                self.login_frame.pack(fill=tk.BOTH, expand=True)
                self.current_user = ""
                self.login_display.config(text="")
            
            # 카메라 버퍼를 비우기 위해 프레임은 계속 읽음
            frame = picam2.capture_array()
            
        elif self.app_state == "LOGIN" or self.app_state == "RESULT":
            # 로그인 화면, 결과 화면에서는 센서 접근 무시
            frame = picam2.capture_array()
            
        elif self.app_state == "MAIN":
            # 1. 온습도 정보 업데이트
            if current_temp is not None and current_hum is not None:
                self.env_label.config(text=f"🌡️ 온도: {current_temp:.1f}°C  |  💧 습도: {current_hum:.1f}%")
                if current_temp >= 20 and current_hum >= 50:
                    self.warning_label.config(text="⚠️ 위생 주의")
                else:
                    self.warning_label.config(text="")

            # 2. 카메라 영상 업데이트 (프레임 캡처)
            frame = picam2.capture_array()
            if frame.shape[-1] == 4:
                frame = cv2.cvtColor(frame, cv2.COLOR_RGBA2BGR)

            # 3. 2.5초마다 쓰레기 탐지 (초음파 센서 무관)
            current_time = time.time()
            if current_time - self.last_detect_time >= 2.5:
                self.last_detect_time = current_time
                
                # YOLO 탐지 실행 (UI 멈춤 현상을 줄이기 위해 짧게 실행)
                results = yolo_model.predict(source=frame, conf=0.6, save=False, verbose=False)
                
                detected_class = None
                if len(results[0].boxes) > 0:
                    class_id = int(results[0].boxes.cls[0].item())
                    detected_class = results[0].names[class_id]

                # 결과 출력 및 포인트 추가
                if detected_class in TRASH_GUIDE:
                    name, guide = TRASH_GUIDE[detected_class]
                    self.status_label.config(text=f"[{name}]\n+10 포인트!", fg="#3498DB")
                    self.guide_label.config(text=guide)
                    self.add_points(10, detected_class)
                else:
                    self.status_label.config(text="쓰레기를\n카메라에 가져다 대세요", fg="#2ECC71")
                    self.guide_label.config(text="")

            # OpenCV 이미지를 Tkinter가 띄울 수 있는 포맷(ImageTk)으로 변환
            frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            img = Image.fromarray(frame_rgb)
            imgtk = ImageTk.PhotoImage(image=img)
            self.video_label.imgtk = imgtk
            self.video_label.configure(image=imgtk)

        # 30ms마다 자기 자신을 다시 호출하여 루프 반복 (약 30FPS)
        self.window.after(30, self.update_gui)

    def reset_state(self):
        self.status_label.config(text="쓰레기를\n카메라에 가져다 대세요", fg="#2ECC71")
        self.guide_label.config(text="")
        self.last_detect_time = time.time() # 메인화면 진입 시점부터 타이머 시작

# 메인 실행부
if __name__ == "__main__":
    root = tk.Tk()
    app = SmartBinApp(root)
    
    root.attributes("-fullscreen", True)
    
    try:
        root.mainloop()
    except KeyboardInterrupt:
        pass
    finally:
        picam2.stop()
        sensor.close()
        dht_device.exit()

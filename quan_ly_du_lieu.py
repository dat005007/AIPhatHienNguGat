import pyodbc
from datetime import datetime

# ================= CẤU HÌNH KẾT NỐI =================
SERVER_NAME = r'MSI' # Thay bằng tên Server SQL của bạn
DATABASE_NAME = 'NguGat'
CONN_STR = f"DRIVER={{ODBC Driver 17 for SQL Server}};SERVER={SERVER_NAME};DATABASE={DATABASE_NAME};Trusted_Connection=yes;"

def get_connection():
    """Tạo và trả về kết nối đến SQL Server"""
    try:
        conn = pyodbc.connect(CONN_STR)
        return conn
    except Exception as e:
        print(f"Lỗi kết nối SQL Server: {e}")
        return None

# ================= CÁC HÀM QUẢN LÝ PHIÊN QUAY =================

def tao_phien_quay():
    """Tạo một phiên camera mới, trả về ID của phiên đó"""
    conn = get_connection()
    if not conn: return None
    
    cursor = conn.cursor()
    thoi_gian_hien_tai = datetime.now()
    
    try:
        # Dùng OUTPUT INSERTED.id để lấy ngay ID vừa tạo
        sql = """
            INSERT INTO PhienQuay (thoi_gian_bat_dau, trang_thai) 
            OUTPUT INSERTED.id 
            VALUES (?, 'Dang_Chay')
        """
        cursor.execute(sql, thoi_gian_hien_tai)
        phien_id = cursor.fetchone()[0]
        conn.commit()
        return phien_id
    except Exception as e:
        print(f"Lỗi khi tạo phiên quay: {e}")
        return None
    finally:
        conn.close()

def dong_phien_quay(phien_id):
    """Đánh dấu kết thúc phiên quay"""
    conn = get_connection()
    if not conn: return
    
    cursor = conn.cursor()
    thoi_gian_ket_thuc = datetime.now()
    
    try:
        sql = "UPDATE PhienQuay SET thoi_gian_ket_thuc = ?, trang_thai = 'Da_Ket_Thuc' WHERE id = ?"
        cursor.execute(sql, (thoi_gian_ket_thuc, phien_id))
        conn.commit()
    except Exception as e:
        print(f"Lỗi khi đóng phiên quay: {e}")
    finally:
        conn.close()

def cap_nhat_tep_video(phien_id, duong_dan_video):
    """Cập nhật đường dẫn file video recording vào DB"""
    conn = get_connection()
    if not conn: return
    
    cursor = conn.cursor()
    try:
        sql = "UPDATE PhienQuay SET tep_video = ? WHERE id = ?"
        cursor.execute(sql, (duong_dan_video, phien_id))
        conn.commit()
    except Exception as e:
        print(f"Lỗi khi cập nhật file video: {e}")
    finally:
        conn.close()

def lay_danh_sach_phien_quay():
    """Lấy danh sách các phiên quay (phục vụ cho UI Dashboard)"""
    conn = get_connection()
    if not conn: return []
    
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT id, thoi_gian_bat_dau, thoi_gian_ket_thuc, tep_video, trang_thai FROM PhienQuay ORDER BY id DESC")
        columns = [column[0] for column in cursor.description]
        results = []
        for row in cursor.fetchall():
            results.append(dict(zip(columns, row)))
        return results
    except Exception as e:
        print(f"Lỗi khi lấy danh sách phiên quay: {e}")
        return []
    finally:
        conn.close()

# ================= CÁC HÀM QUẢN LÝ NHẬT KÝ (LOG) =================

def ghi_nhat_ky(phien_id, loai_su_kien, muc_do=None, hinh_anh=None):
    """Ghi lại cảnh báo ngủ gật hoặc ngáp"""
    if not phien_id:
        print("Cảnh báo: Không có phien_id, bỏ qua ghi nhật ký.")
        return
        
    conn = get_connection()
    if not conn: return
    
    cursor = conn.cursor()
    thoi_gian_hien_tai = datetime.now()
    
    try:
        # Schema mới đã bỏ cột hình ảnh, chỉ ghi 4 trường chính.
        sql = """
            INSERT INTO NhatKy (phien_quay_id, thoi_gian, loai_su_kien, muc_do)
            VALUES (?, ?, ?, ?)
        """
        cursor.execute(sql, (phien_id, thoi_gian_hien_tai, loai_su_kien, muc_do))
        conn.commit()
        print(f"[DB LOG] Đã ghi sự kiện: {loai_su_kien} (Mức độ: {muc_do})")
    except Exception as e:
        print(f"Lỗi khi ghi nhật ký: {e}")
    finally:
        conn.close()
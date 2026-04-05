import quan_ly_du_lieu as ql
id_phien = ql.tao_phien_quay()
print(f"Đã tạo phiên quay ID: {id_phien}")
ql.ghi_nhat_ky(id_phien, "NguGat", 0.15)
ql.dong_phien_quay(id_phien)
print("Hoàn tất!")
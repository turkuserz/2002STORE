# 2002store Ticket Tool

ระบบบอทจัดการ Ticket บน Discord พร้อมเว็บแดชบอร์ดครบวงจร (TH / EN)

## ฟีเจอร์ทั้งหมด (100%)
1. **Flexible Categories & Modal Forms**: แยกหมวดหมู่, Role ทีมงาน, ข้อความต้อนรับ, รูปแบบชื่อห้อง, และฟอร์มคำถามก่อนเปิด Ticket (สูงสุด 5 ข้อ)
2. **Ticket Panels with Live Preview**: ออกแบบ Embed (ปุ่มกด / เมนูเลือก) พร้อมพรีวิวแบบ Discord จริง และกดส่งเข้าห้องในคลิกเดียว
3. **Permanent Chat History (Transcripts)**: บันทึกทุกข้อความและไฟล์แนบ เปิดดูบนเว็บหรือดาวน์โหลดเป็นไฟล์ HTML ได้
4. **In-Depth Analytics**: กราฟสถิติรายวัน, เวลาตอบกลับเฉลี่ย, เวลาปิด Ticket เฉลี่ย, คะแนนความพึงพอใจ, และอันดับทีมงาน
5. **FiveM Integration**: ชุบชีวิต (Revive), วาร์ป (Teleport), และเสกไอเทม (Give Item) ให้ผู้เล่นจากหน้า Ticket
6. **Team Workflow**: กด Claim / Unclaim, `/transfer`, Lock to Claimer, `/add`, `/remove`
7. **Satisfaction Ratings**: ส่ง DM ให้ลูกค้าให้คะแนน 1–5 ดาวพร้อมคำติชมหลังปิด Ticket
8. **Auto-Close**: ปิด Ticket อัตโนมัติเมื่อไม่มีการเคลื่อนไหวตามชั่วโมงที่กำหนด
9. **Blacklist & Limits & Cooldown**: บล็อกผู้ก่อกวน, จำกัดจำนวน Ticket ต่อคน, และป้องกันการกดสแปมเปิดห้อง
10. **Saved Replies (`/tag`) & Keyword Auto-Replies**: ตอบกลับด่วนพร้อมตัวแปรอัตโนมัติ `{user}`, `{ticket_num}`, `{server}`, `{claimer}`

## วิธีรันใช้งาน
1. คัดลอก `.env.example` เป็น `.env` แล้วใส่ค่าจาก [Discord Developer Portal](https://discord.com/developers/applications):
   - `DISCORD_BOT_TOKEN`
   - `DISCORD_CLIENT_ID`
   - `DISCORD_CLIENT_SECRET`
   - `DISCORD_REDIRECT_URI=http://localhost:8000/auth/callback`
   - เปิด **Server Members Intent** และ **Message Content Intent** ในหน้า Bot ของ Discord Developer Portal
2. รันบอทและเว็บแดชบอร์ดพร้อมกัน:
   ```powershell
   .\venv\Scripts\python.exe main.py
   ```
3. เปิดเบราว์เซอร์ไปที่ `http://localhost:8000`

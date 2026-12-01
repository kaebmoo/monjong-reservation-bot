# Mon Jong Reservation Bot

โปรแกรม Python สำหรับตรวจหน้าจองดอยม่อนจอง เก็บสถานะ และแจ้งเตือนผ่าน Telegram บน macOS หรือ Linux โปรแกรมทำงานได้โดยไม่เรียก API ของ AI

ค่าเริ่มต้นคือเส้นทางบ้านมูเซอปากทาง วันที่ **9–10 มกราคม 2570 (2027-01-09 ถึง 2027-01-10)** จำนวน 1 คน พัก 1 คืน เวลาเริ่มตรวจ **08:00 น. ตาม Asia/Bangkok**

เว็บจริงให้ผู้เดินทางยอมรับข้อตกลงและรับรองสุขภาพก่อนเปิดปฏิทิน ใน `CHECK_ONLY` บอตเปิดปฏิทินเองได้เมื่อผู้เดินทางอนุญาตผ่านค่าตั้งทั้งสองตาม [คู่มือการใช้งาน](docs/operations.md) บอตอ่านโควตาที่เว็บตอบสำหรับวันที่เลือก รายละเอียดอยู่ใน [ผลสำรวจเว็บไซต์](docs/website-analysis.md)

## ติดตั้ง

ใช้ Python 3.11 ขึ้นไป แล้วรันจากโฟลเดอร์โปรเจกต์

```bash
scripts/setup.sh
cp -n config/config.example.yaml config/config.yaml
scripts/run.sh validate
```

บน Linux หากเครื่องขาดไลบรารีระบบของ Chromium ให้ติดตั้งด้วยคำสั่งด้านล่างบนเครื่องที่มีสิทธิ์จัดการแพ็กเกจ และใช้บัญชีผู้ใช้ทั่วไปเพื่อรันโปรแกรม

```bash
.venv/bin/python -m playwright install-deps chromium
```

## เลือกโหมด

| โหมด | พฤติกรรมปัจจุบัน |
| --- | --- |
| `CHECK_ONLY` | ตรวจโควตาจากเว็บทางการหลังเปิดปฏิทินตามการอนุญาตของผู้เดินทาง หยุดและแจ้งสถานะหากต้องดำเนินการเอง |
| `DRY_RUN` | เปิดแบบฟอร์มจำลองใน Chromium แบบออฟไลน์ ใช้ข้อมูลและไฟล์ตัวอย่างในตัว หยุดที่ `READY_TO_SUBMIT` และมีฐานข้อมูลแยก |
| `AUTO_BOOK` | มีตัวควบคุมการเปิดใช้และเอนจินสำหรับทดสอบผลการส่ง แต่ตัวเชื่อมเว็บจริงยังรอการยืนยันข้อกำหนดและขั้นตอนจากเว็บ การเรียกใช้กับการเดินทางที่เข้าเงื่อนไขจะแสดง `MANUAL_ACTION_REQUIRED` |

```bash
scripts/run.sh check
scripts/run.sh check --headed --wait-for-calendar 180
scripts/run.sh run --dry-run
scripts/run.sh status
scripts/run.sh history
scripts/run.sh history --dry-run
.venv/bin/python -m pytest -q
```

เมื่อใช้ `--wait-for-calendar` ให้อ่านข้อตกลงและรับรองตนเองในหน้าต่าง Chromium จนหน้าปฏิทินแสดง แล้วรอผลในเทอร์มินัล การยืนยันรายการจริงด้วยตนเองใช้ [หน้าจองทางการ](https://wildlifesanctuaryfca16.com/omkoi/reservation) ในเบราว์เซอร์ปกติ

## ทดลองกรอกแบบฟอร์มจริง

เปิด `.env` ในเครื่องและกรอก `TRAVELER_TITLE`, `TRAVELER_FIRST_NAME`, `TRAVELER_LAST_NAME`, `TRAVELER_NATIONAL_ID`, `TRAVELER_BIRTH_DAY`, `TRAVELER_BIRTH_MONTH`, `TRAVELER_BIRTH_YEAR_BE`, `TRAVELER_PHONE` และพาธไฟล์ `ID_CARD_FILE_PATH` ใช้ปีเกิด พ.ศ. สี่หลัก และไฟล์ PNG/JPG/JPEG ที่เจ้าของอ่านได้เท่านั้น อีเมลใช้ภายหลังในขั้นยืนยันการจอง

```bash
scripts/run.sh preview --date 2027-01-05 --validate-only
scripts/run.sh preview --date 2027-01-05 --accept-terms --confirm-self-certification
```

คำสั่งแรกตรวจข้อมูลในเครื่อง คำสั่งที่สองเปิดเว็บจริงและใช้วันที่ทดลองจาก `--date` ให้ใช้สองธงเมื่อผู้เดินทางยืนยันทั้งข้อตกลง การรับทราบความเสี่ยง และความพร้อมด้านสุขภาพ ธงที่ไม่ได้ระบุจะให้ผู้เดินทางทำขั้นตอนนั้นใน Chromium เมื่อกรอกแบบฟอร์ม แนบภาพ ตรวจสอบ และกด **ถัดไป** สำเร็จ โปรแกรมแสดง `PREVIEW_COMPLETE` ที่หน้าเลือกบริการ

เพิ่ม `--review --allow-service-quotes` เพื่ออนุญาตให้ส่งเลขบัตรประชาชนและวันเกิดไปคำนวณค่าบริการกับเว็บไซต์ทางการ โปรแกรมจะกด **ถัดไป** จากหน้าเลือกบริการ กรอกอีเมลที่ตั้งไว้ แล้วหยุดที่หน้าทบทวนก่อนยืนยันจอง ปรับช่วงพักหลังปุ่มพร้อมได้ที่ `execution.step_delay_seconds` ค่าเริ่มต้นคือ 1 วินาที

## ตั้งค่าและแจ้งเตือน

- ปรับเส้นทาง วันที่ โหมด วันกลับ และวงเงินใน `config/config.yaml` เมื่อไม่มีไฟล์นี้จะใช้ `config/config.example.yaml` โดยอัตโนมัติ
- เปิด Telegram โดยให้ `notification.telegram_enabled: true` แล้วสร้างไฟล์ `.env` ด้วยคำสั่งด้านล่าง กรอก `TELEGRAM_BOT_TOKEN` และ `TELEGRAM_CHAT_ID` ในเครื่อง สามารถเก็บไฟล์ไว้นอก Git แล้วระบุ `MONJONG_ENV_FILE` หรือใช้ `--env-file /path/to/.env` ก่อนคำสั่ง
- โหมดตั้งค่าจาก environment ของโปรเซส ก่อน `.env` แล้วจึง YAML คำสั่ง `check` และ `scheduled` เลือก `CHECK_ONLY` เสมอ และ `run --dry-run` เลือกแบบจำลอง ต้องมีโหมด `AUTO_BOOK` ในค่าตั้งและ `ALLOW_REAL_SUBMISSION=true` จึงจะผ่านการตรวจสิทธิ์เปิดใช้ `--auto-book` แต่เว็บจริงยังใช้ขั้นตอนด้วยตนเอง
- `max_total_price: null` อนุญาตเฉพาะยอดศูนย์ในขั้นตรวจทาน ค่าบริการจริงต้องตรวจบนเว็บไซต์ก่อนยืนยัน

```bash
(umask 077; cp -n .env.example .env)
chmod 600 .env
scripts/run.sh test-notification
```

ตัวตั้งเวลาเริ่มตรวจ 08:00 น. ตามเวลาไทย เว้นวันพุธ รอบเช้ามี 3 ครั้งห่างกันอย่างน้อย 1 นาที เว้นเมื่อเว็บไซต์ให้หยุดหรือเกินกำหนดจอง ก่อนติดตั้งให้ตั้งระบบซิงก์นาฬิกา และเปิดโปรเจกต์จากตำแหน่งที่บัญชีของ scheduler อ่านได้ แล้วรัน `scripts/install_scheduler.sh` ดูขั้นตอนตรวจสถานะ แก้เวลา และหยุดงานใน [คู่มือการใช้งาน](docs/operations.md)

เอกสารเพิ่มเติม [สถาปัตยกรรมและสถานะ](docs/architecture.md) · [การจัดเก็บข้อมูลส่วนบุคคล](docs/security.md)

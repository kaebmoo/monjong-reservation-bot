# คู่มือการใช้งาน

## ตรวจหน้าเว็บและทดลองกรอกข้อมูลบนเว็บจริง

1. กรอกข้อมูลผู้เดินทางตามรายการใน [README](../README.md) ใน `.env` และตั้งไฟล์เอกสารเป็นไฟล์ภาพ PNG/JPG/JPEG ที่มีสิทธิ์ `0600` คำสั่ง `scripts/run.sh preview --date 2027-01-05 --validate-only` ตรวจไฟล์และข้อมูลในเครื่องก่อนเปิดเว็บ
2. รัน `scripts/run.sh preview --date 2027-01-05 --accept-terms --confirm-self-certification` ใน Terminal ธงแรกให้โปรแกรมกดรับข้อตกลงสองหน้าแรกและข้อความหลังเลือกวัน ธงที่สองให้โปรแกรมกดรับรองข้อความเรื่องความเสี่ยงและสุขภาพ หากละธงใด ให้ทำขั้นตอนนั้นเองใน Chromium ภายในช่วงที่โปรแกรมรอ
3. โปรแกรมใช้เส้นทางจาก YAML เลือกวันเข้า 5 มกราคม 2570 หากยังเลือกได้ แล้วกรอกข้อมูล แนบภาพ กด **ตรวจสอบ** และกด **ถัดไป** ค่าเริ่มต้นของ `PREVIEW_COMPLETE` คือหน้า **เลือกบริการที่ต้องการ** หากเพิ่ม `--review --allow-service-quotes` โปรแกรมรอผลคำนวณค่าบริการ กด **ถัดไป** แล้วกรอกอีเมลที่ตั้งไว้บนหน้าทบทวน ปรับช่วงพักหลังปุ่มพร้อมได้ที่ `execution.step_delay_seconds` ค่าเริ่มต้น 1 วินาที
4. ไฟล์แนบและอีเมลอยู่ในแบบฟอร์มที่แสดงใน Chromium ธง `--allow-service-quotes` อนุญาตเฉพาะคำขอคำนวณค่าบริการสองรายการไปยังโดเมนทางการ ซึ่งใช้เลขบัตรประชาชน วันเกิด จำนวนคน และวันเข้า โปรแกรมยังบล็อกคำขอสร้างรายการจองและปิด WebSocket ข้อมูลของรอบทดลองไม่เข้า SQLite และไม่แจ้ง Telegram
5. เมื่อต้องการจองจริง ให้ผู้เดินทางใช้ [หน้าจองทางการ](https://wildlifesanctuaryfca16.com/omkoi/reservation) ตรวจค่าใช้จ่ายและดำเนินการ CAPTCHA ด้วยตนเอง จากนั้นตรวจผลที่หน้า [ตรวจสอบใบลงทะเบียน](https://wildlifesanctuaryfca16.com/omkoi/reservationStatus)

การทดลองวันที่ 5 มกราคมไม่ใช้ค่ากำหนดการหลักวันที่ 9 มกราคม สำหรับโหมดอ่านอย่างเดียวให้ใช้ `check` และสำหรับแบบฟอร์มจำลองออฟไลน์ให้ใช้ `run --dry-run` การจองแบบไร้คนดูแลของ `AUTO_BOOK` ยังรอสิทธิ์จากเว็บไซต์และยังมีขั้นตอน CAPTCHA ตามข้อมูลของผู้เดินทาง

## ตั้งเวลาประจำวัน

เปิดการซิงก์เวลากับเครือข่ายบนเครื่อง งานเริ่มที่ 08:00 น. ตาม `Asia/Bangkok` เว้นวันพุธและตรวจสูงสุด 3 ครั้งต่อเช้า โดยเว้นอย่างน้อย 60 วินาทีระหว่างการเริ่มแต่ละครั้ง หากเว็บไซต์ส่ง `Retry-After` ให้เว้นตามที่ขอ หากถึงวันเดินทาง พ้นกำหนดจอง พบ CAPTCHA หรือเว็บไซต์กำหนดให้หยุด งานจะจบรอบ ระบบรับการเริ่มงานอัตโนมัติภายใน 60 วินาทีแรกหลังเวลาเริ่ม การเปิดเครื่องช้าหรือตื่นจาก sleep หลังหน้าต่างนี้จะข้ามรอบ งานตามเวลาจะเรียกเฉพาะ `CHECK_ONLY`

เมื่อผู้เดินทางให้สิทธิ์รับข้อตกลงและรับรองเรื่องสุขภาพกับความเสี่ยงสำหรับการตรวจอัตโนมัติ ให้ตั้ง `CHECK_ACCEPT_TERMS=true` และ `CHECK_CONFIRM_SELF_CERTIFICATION=true` ใน `.env` เพื่อให้โหมดตรวจเปิดปฏิทินได้ ตั้งค่าใดค่าหนึ่งเป็น `false` เพื่อถอนสิทธิ์นั้น ส่วน `--wait-for-calendar` เปิดให้ผู้เดินทางทำขั้นตอนใน Chromium เอง

### macOS

ตั้ง timezone ของ macOS เป็น Asia/Bangkok และใช้บัญชีที่อยู่ในเซสชันเดสก์ท็อป `launchd` ใช้เวลาท้องถิ่น และรองรับความละเอียดถึงนาที จึงใช้ค่า `check_time` ที่ลงท้ายด้วย `:00`

```bash
scripts/install_scheduler.sh
launchctl print "gui/$(id -u)/com.monjong.reservation"
```

ตัวติดตั้งเก็บชุดรันใน `~/Library/Application Support/MonJongReservation` เพื่อให้ LaunchAgent อ่านได้แม้ macOS จำกัด Documents ชุดรันมีเฉพาะค่าตั้ง Telegram และสิทธิ์เปิดปฏิทินจาก `.env` เมื่อแก้ค่าตั้งหรืออัปเดตโค้ด ให้เรียกสคริปต์ติดตั้งซ้ำ สถานะของงานเช้าอยู่ที่ `private/` และบันทึกที่ `logs/` ภายในโฟลเดอร์นี้

```bash
scripts/run.sh --state-dir "$HOME/Library/Application Support/MonJongReservation/private" history
```

หยุดด้วย `launchctl bootout "gui/$(id -u)/com.monjong.reservation"` และปิดการเปิดใหม่ด้วย `launchctl disable "gui/$(id -u)/com.monjong.reservation"` ดูพฤติกรรมตอนหลับและตื่นจาก [คู่มือ launchd](https://developer.apple.com/library/archive/documentation/MacOSX/Conceptual/BPSystemStartup/Chapters/ScheduledJobs.html)

### Linux

ใช้ systemd แบบผู้ใช้กับบัญชีที่เปิดบริการ user manager ได้ หากตั้งบนเซิร์ฟเวอร์ที่ไม่มีผู้ใช้ล็อกอิน ให้ตรวจนโยบายเครื่องและเปิด linger สำหรับบัญชีนี้เมื่อผู้ดูแลอนุญาต

```bash
scripts/install_scheduler.sh
systemctl --user list-timers monjong-bot.timer
journalctl --user -u monjong-bot.service -n 20
systemd-analyze calendar '*-*-* 08:00:00 Asia/Bangkok'
```

หยุดด้วย `systemctl --user disable --now monjong-bot.timer` และเรียกสคริปต์ติดตั้งซ้ำเมื่อแก้เวลา เวลาใน timer มี timezone กำกับโดยตรง เริ่มที่เวลาที่กำหนดด้วย `AccuracySec=1s` และข้ามรอบที่เครื่องปิด อ่านรูปแบบและความละเอียดได้จาก [systemd.time](https://www.freedesktop.org/software/systemd/man/256/systemd.time.html) และ [systemd.timer](https://www.freedesktop.org/software/systemd/man/256/systemd.timer.html)

## ตรวจผล

- `scripts/run.sh status` แสดงสถานะล่าสุดของเส้นทางและวันเริ่มที่ตั้งไว้ `history` แสดง 20 เหตุการณ์ล่าสุด เพิ่ม `--dry-run` เพื่อดูประวัติจำลอง
- `TRAVELER_AGREEMENT_REQUIRED` หมายถึงต้องเปิดเว็บไซต์และไปต่อด้วยตนเอง ส่วน `OVERNIGHT_STAY_UNVERIFIED` หมายถึงปฏิทินที่ตรวจพบยังยืนยันวันกลับไม่ได้
- `SUBMISSION_UNKNOWN` หมายถึงต้องตรวจรายการเดิมบนเว็บก่อนตัดสินใจจองใหม่ อย่าลบฐานข้อมูลเพื่อปลดสถานะนี้
- `EXPIRED` เริ่มเมื่อถึงวันเดินทางตามเวลาไทย ตัวตั้งเวลาอาจยังเรียกโปรแกรม แต่โปรแกรมจบก่อนเปิดเบราว์เซอร์
- `ALREADY_RUNNING` คือรอบถัดมายุติเพราะมีรอบเดิมที่ใช้ฐานข้อมูลเดียวกันอยู่
- `TELEGRAM_DELIVERY_FAILED` ปรากฏใน `logs/monjong.log` ตรวจ token, chat ID และสิทธิ์ของบอตผ่าน `test-notification`

รหัสออกของรอบตรวจคือ `0` สำหรับผลปกติ `1` สำหรับข้อผิดพลาด และ `2` สำหรับผลไม่ทราบ ต้องดำเนินการด้วยตนเอง หรือขั้นเตรียมรายการไม่ผ่าน

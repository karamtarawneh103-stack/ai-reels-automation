import os
import smtplib
import ssl
import sys
from email.message import EmailMessage


RECIPIENT = os.getenv("EMAIL_TO", "aa104@yahoo.com").strip()


def main():
    status = (sys.argv[1] if len(sys.argv) > 1 else "unknown").strip().lower()
    host = os.getenv("SMTP_HOST", "").strip()
    username = os.getenv("SMTP_USERNAME", "").strip()
    password = os.getenv("SMTP_PASSWORD", "").strip()
    port = int(os.getenv("SMTP_PORT", "587"))

    if not all((host, username, password, RECIPIENT)):
        print(
            "EMAIL_NOTIFICATION_SKIPPED: configure SMTP_HOST, SMTP_PORT, "
            "SMTP_USERNAME and SMTP_PASSWORD in GitHub Actions secrets."
        )
        return

    job_id = os.getenv("JOB_ID", "").strip() or "Not available"
    run_url = os.getenv("GITHUB_RUN_URL", "").strip()
    post_url = os.getenv("INSTAGRAM_POST_URL", "").strip()

    messages = {
        "created": (
            "تم إنشاء فيديو جديد بنجاح",
            "تم إنشاء الفيديو ورفعه إلى مساحة التخزين، وهو الآن جاهز لمرحلة النشر على إنستغرام.",
        ),
        "success": (
            "تم نشر فيديو جديد على Instagram",
            "اكتملت عملية نشر الفيديو على حساب Instagram بنجاح.",
        ),
        "no_content": (
            "لا يوجد فيديو جاهز للنشر حالياً",
            "لم يعثر النظام على فيديو جديد اجتاز فحوصات الجودة. لم يتم نشر أي محتوى في هذه الدورة.",
        ),
        "failure": (
            "تعذّر تأكيد نشر الفيديو على Instagram",
            "لم يتم تأكيد اكتمال النشر. قد تتطلب الحالة مراجعة سجل GitHub Actions قبل أي محاولة إعادة نشر.",
        ),
        "generation_failed": (
            "فشل إنشاء الفيديو",
            "لم تكتمل عملية إنشاء الفيديو. يرجى مراجعة سجل GitHub Actions لمعرفة تفاصيل الخطأ.",
        ),
    }
    subject, description = messages.get(
        status,
        ("تحديث من نظام نشر الفيديوهات", f"حالة العملية: {status}"),
    )

    body = [
        description,
        "",
        f"رقم العملية: {job_id}",
    ]
    if post_url:
        body.extend(["", f"رابط المنشور: {post_url}"])
    if run_url:
        body.extend(["", f"سجل التشغيل: {run_url}"])

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = username
    message["To"] = RECIPIENT
    message.set_content("\n".join(body))

    context = ssl.create_default_context()
    with smtplib.SMTP(host, port, timeout=30) as server:
        server.ehlo()
        server.starttls(context=context)
        server.ehlo()
        server.login(username, password)
        server.send_message(message)

    print(f"EMAIL_NOTIFICATION_SENT status={status} recipient={RECIPIENT}")


if __name__ == "__main__":
    main()

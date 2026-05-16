import base64
import io
import os
import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from azure.data.tables import UpdateMode, TableServiceClient
from azure.identity import DefaultAzureCredential
from azure.storage.blob import BlobServiceClient, ContentSettings
from azure.storage.queue import QueueServiceClient
from flask import Flask, Response, abort, redirect, render_template, request, session, url_for
from PIL import Image


app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "local-dog-wellcare-secret")
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024

AZURE_STORAGE_ACCOUNT_NAME = os.environ["AZURE_STORAGE_ACCOUNT_NAME"]
AZURE_TABLE_NAME = os.environ.get("AZURE_TABLE_NAME", "CanisCareBookings")
AZURE_BLOB_CONTAINER_NAME = os.environ.get("AZURE_BLOB_CONTAINER_NAME", "canis-care-photos")
AZURE_QUEUE_NAME = os.environ.get("AZURE_QUEUE_NAME", "canis-care-events")

ADMIN_USERNAME = "admin"
ADMIN_PASSWORD = "admin"
PARTITION_KEY = "booking"
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
SLOT_TIMES = [f"{hour:02d}:00" for hour in range(9, 17)]
STATUSES = ["Requested", "Confirmed", "Completed", "Cancelled"]
MAX_IMAGE_SIZE = (1600, 1600)


def get_credential():
    return DefaultAzureCredential(exclude_interactive_browser_credential=True)


def get_blob_container():
    account_url = f"https://{AZURE_STORAGE_ACCOUNT_NAME}.blob.core.windows.net"
    client = BlobServiceClient(account_url=account_url, credential=get_credential())
    return client.get_container_client(AZURE_BLOB_CONTAINER_NAME)


def get_table_client():
    endpoint = f"https://{AZURE_STORAGE_ACCOUNT_NAME}.table.core.windows.net"
    service = TableServiceClient(endpoint=endpoint, credential=get_credential())
    return service.get_table_client(AZURE_TABLE_NAME)


def get_queue_client():
    account_url = f"https://{AZURE_STORAGE_ACCOUNT_NAME}.queue.core.windows.net"
    service = QueueServiceClient(account_url=account_url, credential=get_credential())
    return service.get_queue_client(AZURE_QUEUE_NAME)


def allowed_file(filename):
    _, extension = os.path.splitext(filename.lower())
    return extension in ALLOWED_EXTENSIONS


def decode_pasted_image(data_url):
    if not data_url:
        return None, None, None

    header, _, encoded = data_url.partition(",")
    if not encoded or ";base64" not in header or not header.startswith("data:image/"):
        raise ValueError("Pasted image data is invalid.")

    content_type = header.removeprefix("data:").split(";", 1)[0]
    extension = {
        "image/jpeg": ".jpg",
        "image/png": ".png",
        "image/gif": ".gif",
        "image/webp": ".webp",
    }.get(content_type)
    if not extension:
        raise ValueError("Paste a JPG, PNG, GIF, or WEBP image.")

    return base64.b64decode(encoded), content_type, extension


def read_image_from_request():
    image = request.files.get("dog_photo")
    if image and image.filename:
        if not allowed_file(image.filename):
            raise ValueError("Use a JPG, PNG, GIF, or WEBP image.")

        image_bytes = image.read()
        if not image_bytes:
            raise ValueError("Uploaded image is empty.")

        _, extension = os.path.splitext(image.filename.lower())
        return image_bytes, image.mimetype or "application/octet-stream", extension

    pasted_data = request.form.get("pasted_image", "").strip()
    image_bytes, content_type, extension = decode_pasted_image(pasted_data)
    if image_bytes:
        return image_bytes, content_type, extension

    raise ValueError("Add a dog photo by uploading or pasting an image.")


def make_thumbnail(image_bytes):
    with Image.open(io.BytesIO(image_bytes)) as image:
        image.thumbnail((128, 128))
        if image.mode not in ("RGB", "RGBA"):
            image = image.convert("RGB")

        output = io.BytesIO()
        image_format = "PNG" if image.mode == "RGBA" else "JPEG"
        image.save(output, format=image_format, optimize=True, quality=85)
        return output.getvalue(), "image/png" if image_format == "PNG" else "image/jpeg"


def compact_image(image_bytes):
    with Image.open(io.BytesIO(image_bytes)) as image:
        image.thumbnail(MAX_IMAGE_SIZE)
        if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
            canvas = Image.new("RGB", image.size, (255, 255, 255))
            canvas.paste(image.convert("RGBA"), mask=image.convert("RGBA").getchannel("A"))
            image = canvas
        elif image.mode != "RGB":
            image = image.convert("RGB")

        output = io.BytesIO()
        image.save(output, format="JPEG", optimize=True, quality=82)
        return output.getvalue(), "image/jpeg", ".jpg"


def upload_blob(container, blob_name, content, content_type):
    blob = container.get_blob_client(blob_name)
    blob.upload_blob(content, overwrite=True, content_settings=ContentSettings(content_type=content_type))


def load_bookings():
    table = get_table_client()
    entities = table.query_entities(f"PartitionKey eq '{PARTITION_KEY}'")
    bookings = []
    for entity in entities:
        appointment_time = entity.get("appointment_time", "")
        end_time = ""
        if appointment_time in SLOT_TIMES:
            end_time = f"{int(appointment_time[:2]) + 1:02d}:00"

        bookings.append(
            {
                "id": entity["RowKey"],
                "email": entity.get("email", ""),
                "dog_name": entity.get("dog_name", ""),
                "appointment_date": entity.get("appointment_date", ""),
                "appointment_time": appointment_time,
                "appointment_end_time": end_time,
                "status": entity.get("status", "Requested"),
                "timestamp": entity.get("timestamp", ""),
                "original_blob": entity.get("original_blob", ""),
                "thumbnail_blob": entity.get("thumbnail_blob", ""),
            }
        )
    bookings.sort(key=lambda item: item["timestamp"], reverse=True)
    return bookings


def load_calendar_days(bookings, day_count=14):
    occupied = defaultdict(set)
    for booking in bookings:
        if booking["status"] != "Cancelled" and booking["appointment_date"] and booking["appointment_time"]:
            occupied[booking["appointment_date"]].add(booking["appointment_time"])

    today = date.today()
    days = []
    for offset in range(day_count):
        current = today + timedelta(days=offset)
        day_key = current.isoformat()
        days.append(
            {
                "date": day_key,
                "label": current.strftime("%a %d %b"),
                "slots": [
                    {
                        "time": slot,
                        "end": f"{int(slot[:2]) + 1:02d}:00",
                        "occupied": slot in occupied[day_key],
                    }
                    for slot in SLOT_TIMES
                ],
            }
        )
    return days


def slot_is_available(appointment_date, appointment_time):
    bookings = load_bookings()
    for booking in bookings:
        if (
            booking["status"] != "Cancelled"
            and booking["appointment_date"] == appointment_date
            and booking["appointment_time"] == appointment_time
        ):
            return False
    return True


def render_booking_form(error=None):
    bookings = load_bookings()
    return render_template("index.html", calendar_days=load_calendar_days(bookings), error=error)


def admin_required():
    return session.get("admin") is True


@app.route("/", methods=["GET"])
def index():
    return render_booking_form()


@app.route("/book", methods=["POST"])
def create_booking():
    email = request.form.get("email", "").strip()
    dog_name = request.form.get("dog_name", "").strip()
    appointment_date = request.form.get("appointment_date", "").strip()
    appointment_time = request.form.get("appointment_time", "").strip()

    if not email or not dog_name or not appointment_date or not appointment_time:
        return render_booking_form("Fill in dog name, owner email, and an appointment slot."), 400

    if appointment_time not in SLOT_TIMES:
        return render_booking_form("Choose one of the 1-hour slots between 09:00 and 17:00."), 400

    try:
        appointment_day = date.fromisoformat(appointment_date)
    except ValueError:
        return render_booking_form("Choose a valid appointment date."), 400

    if appointment_day < date.today():
        return render_booking_form("Choose today or a future date."), 400

    if not slot_is_available(appointment_date, appointment_time):
        return render_booking_form("That slot is already occupied. Choose another time."), 409

    try:
        image_bytes, content_type, extension = read_image_from_request()
    except ValueError as exc:
        return render_booking_form(str(exc)), 400

    image_bytes, content_type, extension = compact_image(image_bytes)
    booking_id = uuid.uuid4().hex
    original_blob = f"bookings/originals/{booking_id}{extension}"
    thumbnail_blob = f"bookings/thumbs/{booking_id}.jpg"
    thumbnail_bytes, thumbnail_content_type = make_thumbnail(image_bytes)

    container = get_blob_container()
    upload_blob(container, original_blob, image_bytes, content_type)
    upload_blob(container, thumbnail_blob, thumbnail_bytes, thumbnail_content_type)

    timestamp = datetime.now(timezone.utc).isoformat()
    table = get_table_client()
    table.create_entity(
        {
            "PartitionKey": PARTITION_KEY,
            "RowKey": booking_id,
            "email": email[:120],
            "dog_name": dog_name[:80],
            "appointment_date": appointment_date,
            "appointment_time": appointment_time,
            "status": "Requested",
            "timestamp": timestamp,
            "original_blob": original_blob,
            "thumbnail_blob": thumbnail_blob,
        }
    )

    queue = get_queue_client()
    event = base64.b64encode(f"booking-created:{booking_id}".encode("utf-8")).decode("utf-8")
    queue.send_message(event)

    return redirect(url_for("index", booked="1"))


@app.route("/admin", methods=["GET", "POST"])
def admin():
    if request.method == "POST":
        username = request.form.get("username", "")
        password = request.form.get("password", "")
        if username == ADMIN_USERNAME and password == ADMIN_PASSWORD:
            session["admin"] = True
            return redirect(url_for("admin"))
        return render_template("admin_login.html", error="Invalid credentials.")

    if not admin_required():
        return render_template("admin_login.html")

    return render_template("admin.html", bookings=load_bookings(), statuses=STATUSES)


@app.route("/admin/logout", methods=["POST"])
def admin_logout():
    session.clear()
    return redirect(url_for("admin"))


@app.route("/admin/bookings/<booking_id>/status", methods=["POST"])
def update_booking_status(booking_id):
    if not admin_required():
        abort(403)

    status = request.form.get("status", "")
    if status not in STATUSES:
        abort(400)

    table = get_table_client()
    entity = table.get_entity(partition_key=PARTITION_KEY, row_key=booking_id)
    entity["status"] = status
    table.update_entity(entity=entity, mode=UpdateMode.MERGE)

    queue = get_queue_client()
    event = base64.b64encode(f"booking-status:{booking_id}:{status}".encode("utf-8")).decode("utf-8")
    queue.send_message(event)

    return redirect(url_for("admin"))


@app.route("/image/<path:blob_name>", methods=["GET"])
def image(blob_name):
    if not blob_name.startswith("bookings/"):
        abort(404)

    container = get_blob_container()
    blob = container.get_blob_client(blob_name)
    if not blob.exists():
        abort(404)

    downloader = blob.download_blob()
    properties = blob.get_blob_properties()
    return Response(downloader.readall(), mimetype=properties.content_settings.content_type)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))

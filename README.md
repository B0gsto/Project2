# Canis Care Dog Wellcare Booking

This is an Azure-hosted dog wellcare booking application for the course requirement: an Azure implementation using more than three Azure services.

Customers request appointments by entering a dog name, owner email, dog photo, and a 1-hour calendar slot. The calendar shows occupied slots and only allows appointments from 09:00 to 17:00. The photo can be uploaded with the file picker or pasted directly into the form with Ctrl+V. Staff use a simple admin page to review bookings and update their status.

Admin credentials are intentionally hardcoded for the demo:

```text
username: admin
password: admin
```

## Azure Services

The deployment script creates these Azure resources in Italy North (`italynorth`):

1. Azure Storage Account
2. Azure App Service Plan
3. Azure Web App
4. Log Analytics Workspace
5. Application Insights

The app also uses these Azure Storage services:

- Blob Storage for dog photos and thumbnails
- Table Storage for booking records
- Queue Storage for booking-created and status-change events

The running app does not store API keys or storage connection strings. The Web App uses a system-assigned managed identity with Azure RBAC permissions.

## Project Structure

```text
.
├── app.py
├── requirements.txt
├── local.settings.json
├── templates/
│   ├── admin.html
│   ├── admin_login.html
│   └── index.html
├── scripts/
│   └── create_azure_resources.sh
└── README.md
```

## Local Development

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Sign in with Azure CLI:

```bash
az login
```

Export settings:

```bash
export AZURE_STORAGE_ACCOUNT_NAME="<your-storage-account-name>"
export AZURE_TABLE_NAME="CanisCareBookings"
export AZURE_BLOB_CONTAINER_NAME="canis-care-photos"
export AZURE_QUEUE_NAME="canis-care-events"
```

Run locally:

```bash
flask --app app run --debug --port 8000
```

Open:

```text
http://localhost:8000
```

Admin page:

```text
http://localhost:8000/admin
```

## Create Azure Resources

Use the active subscription from `az login`:

```bash
az account show
```

Create all resources in Italy North:

```bash
chmod +x scripts/create_azure_resources.sh
scripts/create_azure_resources.sh
```

## Deploy Code

```bash
zip -r app.zip app.py templates requirements.txt

az webapp deploy \
  --resource-group "$RESOURCE_GROUP" \
  --name "$WEB_APP" \
  --src-path app.zip \
  --type zip \
  --async true \
  --clean true \
  --restart true \
  --track-status false
```

Open:

```bash
echo "https://${WEB_APP}.azurewebsites.net"
```

## What the App Does

When a customer submits a booking:

1. The app validates the selected 1-hour slot from 09:00 to 17:00.
2. The dog photo is read from either uploaded file input or pasted image data.
3. The original photo is uploaded to Blob Storage under `bookings/originals/`.
4. A 128px thumbnail is generated with Pillow and uploaded under `bookings/thumbs/`.
5. Booking metadata is stored in Table Storage using partition key `booking`.
6. A queue event is sent to Queue Storage.
7. The customer calendar marks occupied slots as unavailable.
8. The admin page shows all appointment information and allows status updates: Requested, Confirmed, Completed, Cancelled.

## Clean Up

```bash
az group delete --name "$RESOURCE_GROUP" --yes
```

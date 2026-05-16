#!/usr/bin/env bash
set -euo pipefail

# Uses the currently selected Azure subscription from `az login`.
# Every regional resource is created in Italy North.

LOCATION="${LOCATION:-italynorth}"
RESOURCE_GROUP="${RESOURCE_GROUP:-rg-canis-care}"
TABLE_NAME="${AZURE_TABLE_NAME:-CanisCareBookings}"
BLOB_CONTAINER="${AZURE_BLOB_CONTAINER_NAME:-canis-care-photos}"
QUEUE_NAME="${AZURE_QUEUE_NAME:-canis-care-events}"

SUFFIX="${RESOURCE_SUFFIX:-$(openssl rand -hex 3)}"
STORAGE_ACCOUNT="${STORAGE_ACCOUNT:-gbitaly${SUFFIX}}"
APP_SERVICE_PLAN="${APP_SERVICE_PLAN:-asp-canis-care-${SUFFIX}}"
WEB_APP="${WEB_APP:-app-canis-care-${SUFFIX}}"
LOG_ANALYTICS_WORKSPACE="${LOG_ANALYTICS_WORKSPACE:-log-canis-care-${SUFFIX}}"
APP_INSIGHTS="${APP_INSIGHTS:-appi-canis-care-${SUFFIX}}"

if ! command -v az >/dev/null 2>&1; then
  echo "Azure CLI is not installed or not on PATH." >&2
  exit 1
fi

if ! az account show >/dev/null 2>&1; then
  echo "You are not logged in. Run: az login" >&2
  exit 1
fi

SUBSCRIPTION_NAME="$(az account show --query name -o tsv)"
SUBSCRIPTION_ID="$(az account show --query id -o tsv)"

echo "Using subscription: ${SUBSCRIPTION_NAME} (${SUBSCRIPTION_ID})"
echo "Creating resources in: ${LOCATION}"
echo "Resource group: ${RESOURCE_GROUP}"
echo "Storage account: ${STORAGE_ACCOUNT}"
echo "App Service plan: ${APP_SERVICE_PLAN}"
echo "Web app: ${WEB_APP}"

for PROVIDER in Microsoft.Storage Microsoft.Web Microsoft.Insights Microsoft.OperationalInsights; do
  STATE="$(az provider show --namespace "${PROVIDER}" --query registrationState -o tsv 2>/dev/null || true)"
  if [[ "${STATE}" != "Registered" ]]; then
    echo "Registering provider: ${PROVIDER}"
    az provider register --namespace "${PROVIDER}" --output none
  fi
done

echo "Waiting for required providers..."
for PROVIDER in Microsoft.Storage Microsoft.Web Microsoft.Insights Microsoft.OperationalInsights; do
  for ATTEMPT in {1..60}; do
    STATE="$(az provider show --namespace "${PROVIDER}" --query registrationState -o tsv 2>/dev/null || true)"
    if [[ "${STATE}" == "Registered" ]]; then
      break
    fi

    if [[ "${ATTEMPT}" == "60" ]]; then
      echo "${PROVIDER} registration did not finish in time. Current state: ${STATE:-unknown}" >&2
      exit 1
    fi

    echo "${PROVIDER} state: ${STATE:-unknown}. Waiting 10 seconds..."
    sleep 10
  done
done

echo "Checking Italy North App Service support..."
if ! az appservice list-locations --sku B1 --linux-workers-enabled --query "[?name=='Italy North']" -o tsv | grep -q "Italy North"; then
  echo "B1 Linux App Service is not available for this subscription in Italy North." >&2
  exit 1
fi

az group create \
  --name "${RESOURCE_GROUP}" \
  --location "${LOCATION}" \
  --output table

az storage account create \
  --name "${STORAGE_ACCOUNT}" \
  --resource-group "${RESOURCE_GROUP}" \
  --location "${LOCATION}" \
  --sku Standard_LRS \
  --kind StorageV2 \
  --min-tls-version TLS1_2 \
  --allow-blob-public-access false \
  --output table

STORAGE_CONNECTION_STRING="$(az storage account show-connection-string \
  --name "${STORAGE_ACCOUNT}" \
  --resource-group "${RESOURCE_GROUP}" \
  --query connectionString \
  --output tsv)"

az storage container create \
  --name "${BLOB_CONTAINER}" \
  --connection-string "${STORAGE_CONNECTION_STRING}" \
  --output table

az storage table create \
  --name "${TABLE_NAME}" \
  --connection-string "${STORAGE_CONNECTION_STRING}" \
  --output table

az storage queue create \
  --name "${QUEUE_NAME}" \
  --connection-string "${STORAGE_CONNECTION_STRING}" \
  --output table

az appservice plan create \
  --name "${APP_SERVICE_PLAN}" \
  --resource-group "${RESOURCE_GROUP}" \
  --location "${LOCATION}" \
  --is-linux \
  --sku B1 \
  --output table

az webapp create \
  --name "${WEB_APP}" \
  --resource-group "${RESOURCE_GROUP}" \
  --plan "${APP_SERVICE_PLAN}" \
  --runtime "PYTHON:3.11" \
  --output table

az webapp identity assign \
  --name "${WEB_APP}" \
  --resource-group "${RESOURCE_GROUP}" \
  --output table

PRINCIPAL_ID="$(az webapp identity show \
  --name "${WEB_APP}" \
  --resource-group "${RESOURCE_GROUP}" \
  --query principalId \
  --output tsv)"

STORAGE_ID="$(az storage account show \
  --name "${STORAGE_ACCOUNT}" \
  --resource-group "${RESOURCE_GROUP}" \
  --query id \
  --output tsv)"

echo "Assigning storage data roles to the web app managed identity..."
for ROLE in "Storage Blob Data Contributor" "Storage Table Data Contributor" "Storage Queue Data Contributor"; do
  az role assignment create \
    --assignee-object-id "${PRINCIPAL_ID}" \
    --assignee-principal-type ServicePrincipal \
    --role "${ROLE}" \
    --scope "${STORAGE_ID}" \
    --output none || true
done

az monitor log-analytics workspace create \
  --resource-group "${RESOURCE_GROUP}" \
  --workspace-name "${LOG_ANALYTICS_WORKSPACE}" \
  --location "${LOCATION}" \
  --output table

WORKSPACE_ID="$(az monitor log-analytics workspace show \
  --resource-group "${RESOURCE_GROUP}" \
  --workspace-name "${LOG_ANALYTICS_WORKSPACE}" \
  --query id \
  --output tsv)"

az monitor app-insights component create \
  --app "${APP_INSIGHTS}" \
  --location "${LOCATION}" \
  --resource-group "${RESOURCE_GROUP}" \
  --workspace "${WORKSPACE_ID}" \
  --application-type web \
  --output table

APPINSIGHTS_CONNECTION_STRING="$(az monitor app-insights component show \
  --app "${APP_INSIGHTS}" \
  --resource-group "${RESOURCE_GROUP}" \
  --query connectionString \
  --output tsv)"

az webapp config appsettings set \
  --name "${WEB_APP}" \
  --resource-group "${RESOURCE_GROUP}" \
  --settings \
    AZURE_STORAGE_ACCOUNT_NAME="${STORAGE_ACCOUNT}" \
    AZURE_TABLE_NAME="${TABLE_NAME}" \
    AZURE_BLOB_CONTAINER_NAME="${BLOB_CONTAINER}" \
    AZURE_QUEUE_NAME="${QUEUE_NAME}" \
    APPLICATIONINSIGHTS_CONNECTION_STRING="${APPINSIGHTS_CONNECTION_STRING}" \
    SCM_DO_BUILD_DURING_DEPLOYMENT=true \
  --output table

az webapp config set \
  --name "${WEB_APP}" \
  --resource-group "${RESOURCE_GROUP}" \
  --startup-file "gunicorn --bind=0.0.0.0 --timeout 600 app:app" \
  --output table

cat <<EOF

Resources created in Italy North.

Azure resources:
  1. Storage account: ${STORAGE_ACCOUNT}
  2. App Service plan: ${APP_SERVICE_PLAN}
  3. Web App: ${WEB_APP}
  4. Log Analytics workspace: ${LOG_ANALYTICS_WORKSPACE}
  5. Application Insights: ${APP_INSIGHTS}

Storage services used by the app:
  - Blob Storage container: ${BLOB_CONTAINER}
  - Table Storage table: ${TABLE_NAME}
  - Queue Storage queue: ${QUEUE_NAME}

No OpenAI API key or storage connection string is stored in the app.
The Web App uses its system-assigned managed identity with RBAC.

Deploy the code:
  az webapp up --name "${WEB_APP}" --resource-group "${RESOURCE_GROUP}" --runtime "PYTHON:3.11"

Or deploy with zip:
  zip -r app.zip app.py templates requirements.txt
  az webapp deploy --resource-group "${RESOURCE_GROUP}" --name "${WEB_APP}" --src-path app.zip --type zip

Open:
  https://${WEB_APP}.azurewebsites.net

To reuse these names later:
  export RESOURCE_GROUP="${RESOURCE_GROUP}"
  export STORAGE_ACCOUNT="${STORAGE_ACCOUNT}"
  export APP_SERVICE_PLAN="${APP_SERVICE_PLAN}"
  export WEB_APP="${WEB_APP}"
EOF

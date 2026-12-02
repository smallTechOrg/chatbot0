#!/bin/bash
# One-time GCP setup for the Cloud Run deploy in .github/workflows/deploy.yml.
#
# Run it once per project, by someone with Owner (or IAM Admin + Service Usage
# Admin) on the project. It is safe to run again: every step skips what exists.
#
#   PROJECT_ID=ai-agent-boilerplate0 REGION=us-central1 \
#   DEPLOY_SA=github-deployer@ai-agent-boilerplate0.iam.gserviceaccount.com \
#   ./scripts/gcp_setup.sh
#
# DEPLOY_SA is the service account the deploy workflow acts as, keyless through
# Workload Identity Federation (provider chatbot0-github in the infra repo). It gets the roles the
# workflow needs; nothing else is changed on it.
set -euo pipefail

PROJECT_ID="${PROJECT_ID:?set PROJECT_ID}"
REGION="${REGION:-us-central1}"
DEPLOY_SA="${DEPLOY_SA:?set DEPLOY_SA to the GitHub deploy service account email}"
AR_REPOSITORY="zero-sales-agent"
RUNTIME_SA="zero-sales-agent-run@${PROJECT_ID}.iam.gserviceaccount.com"
SCHEDULER_SA="zero-scheduler@${PROJECT_ID}.iam.gserviceaccount.com"
# CHATBOT0_SECRET_KEY encrypts stored WhatsApp tokens and signs the session
# cookie. CHATBOT0_ZER0_CLIENT_SECRET is chatbot0's OIDC client secret at Zer0 (the only sign-in): every deploy
# mounts it, so create it before the first deploy. This script skips it until it exists (then run it again).
# CHATBOT0_SECRET_KEY_PREVIOUS exists only while CHATBOT0_SECRET_KEY is being rotated (DEPLOYMENT.md): run this
# again after creating it.
# chatbot0-router0-api-key and chatbot0-staging-router0-api-key hold each deployment's router0 token (every LLM
# call goes through router0); the deploy mounts one once it has a version.
SECRETS=(POSTGRES_URL SLACK_WEBHOOK_URL CHATBOT0_SECRET_KEY CHATBOT0_MCP_TOKEN
  CHATBOT0_ZER0_CLIENT_SECRET CHATBOT0_SECRET_KEY_PREVIOUS chatbot0-router0-api-key chatbot0-staging-router0-api-key)
OPTIONAL_SECRETS=" CHATBOT0_ZER0_CLIENT_SECRET CHATBOT0_SECRET_KEY_PREVIOUS chatbot0-router0-api-key chatbot0-staging-router0-api-key "

gcloud config set project "$PROJECT_ID" >/dev/null

echo "== Enabling APIs"
gcloud services enable \
  run.googleapis.com \
  artifactregistry.googleapis.com \
  cloudscheduler.googleapis.com \
  secretmanager.googleapis.com \
  iamcredentials.googleapis.com

echo "== Artifact Registry repository ${AR_REPOSITORY} (${REGION})"
gcloud artifacts repositories describe "$AR_REPOSITORY" --location "$REGION" >/dev/null 2>&1 \
  || gcloud artifacts repositories create "$AR_REPOSITORY" \
       --location "$REGION" --repository-format docker \
       --description "Zer0 sales agent images"

# Keep the image store small: delete images older than 30 days, but always
# keep the 20 newest so a rollback target is there.
POLICY_FILE="$(mktemp)"
trap 'rm -f "$POLICY_FILE"' EXIT
cat > "$POLICY_FILE" <<'EOF'
[
  {"name": "keep-recent", "action": {"type": "Keep"}, "mostRecentVersions": {"keepCount": 20}},
  {"name": "delete-old", "action": {"type": "Delete"}, "condition": {"olderThan": "30d"}}
]
EOF
gcloud artifacts repositories set-cleanup-policies "$AR_REPOSITORY" \
  --location "$REGION" --policy "$POLICY_FILE" >/dev/null

create_sa() {
  local email="$1" display="$2"
  local name="${email%%@*}"
  gcloud iam service-accounts describe "$email" >/dev/null 2>&1 \
    || gcloud iam service-accounts create "$name" --display-name "$display"
}

echo "== Service accounts"
create_sa "$RUNTIME_SA" "Zer0 sales agent (Cloud Run runtime)"
create_sa "$SCHEDULER_SA" "Zer0 sales agent (Cloud Scheduler invoker)"

echo "== Runtime account reads the app secrets"
for secret in "${SECRETS[@]}"; do
  if [[ "$OPTIONAL_SECRETS" == *" $secret "* ]] && ! gcloud secrets describe "$secret" >/dev/null 2>&1; then
    echo "   (skipped $secret: not created yet; create it, then run this again)"
    continue
  fi
  gcloud secrets add-iam-policy-binding "$secret" \
    --member "serviceAccount:${RUNTIME_SA}" \
    --role roles/secretmanager.secretAccessor >/dev/null
done

echo "== Deploy account (${DEPLOY_SA}) can build, deploy and schedule"
# secretmanager.viewer is metadata only (never a secret's value): the deploy checks whether
# CHATBOT0_SECRET_KEY_PREVIOUS exists and whether a router0 token secret has a version.
for role in roles/run.admin roles/artifactregistry.writer roles/cloudscheduler.admin roles/secretmanager.viewer; do
  gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member "serviceAccount:${DEPLOY_SA}" --role "$role" --condition None >/dev/null
done
# Deploying a service as RUNTIME_SA, and a scheduler job that signs tokens as
# SCHEDULER_SA, both need "act as" on that account.
for sa in "$RUNTIME_SA" "$SCHEDULER_SA"; do
  gcloud iam service-accounts add-iam-policy-binding "$sa" \
    --member "serviceAccount:${DEPLOY_SA}" \
    --role roles/iam.serviceAccountUser >/dev/null
done

cat <<EOF

Done. Next: set the GitHub variables listed in DEPLOYMENT.md and push to
staging.
EOF

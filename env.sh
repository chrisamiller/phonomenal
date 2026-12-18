# Project-local environment for deploying. Source it from bash or zsh:  source env.sh
# deploy.sh sources it for you.
#
# It keeps gcloud and Docker settings inside this folder, so nothing here touches
# ~/.config/gcloud or ~/.docker/config.json:
#   .gcloud/  this project's gcloud login, project and region, plus the credentials the
#             Python tools use (application-default login)
#   .docker/  Docker settings that use gcloud to push to Artifact Registry
# Both folders are ignored by git, Docker and gcloud, so they never reach the repo or an image.
#
# First time only (in a terminal that has sourced this file):
#   gcloud auth login
#   gcloud auth application-default login
#   gcloud auth application-default set-quota-project $PROJECT_ID

if [ -n "${BASH_SOURCE[0]:-}" ]; then _spelling_root=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
else _spelling_root=$(cd "$(dirname "${(%):-%x}")" && pwd); fi   # zsh

[ -f "$_spelling_root/deploy.env" ] && . "$_spelling_root/deploy.env"
export PROJECT_ID REGION=${REGION:-us-central1} SERVICE=${SERVICE:-spelling}

# gcloud: settings and credentials in .gcloud/. The Google Python libraries also find the
# application-default credentials there through CLOUDSDK_CONFIG.
export CLOUDSDK_CONFIG="$_spelling_root/.gcloud"
mkdir -p "$CLOUDSDK_CONFIG"
[ -n "${PROJECT_ID:-}" ] && export CLOUDSDK_CORE_PROJECT=$PROJECT_ID
export CLOUDSDK_RUN_REGION=$REGION

# Docker: settings in .docker/. Plugins (buildx) are linked from Docker Desktop's folder.
# Image pushes to Artifact Registry log in through docker-credential-gcloud, which reads
# CLOUDSDK_CONFIG above.
export DOCKER_CONFIG="$_spelling_root/.docker"
mkdir -p "$DOCKER_CONFIG"
[ -e "$DOCKER_CONFIG/cli-plugins" ] || ln -s "$HOME/.docker/cli-plugins" "$DOCKER_CONFIG/cli-plugins"
if [ ! -f "$DOCKER_CONFIG/config.json" ]; then
  cat > "$DOCKER_CONFIG/config.json" <<EOF
{
  "credsStore": "desktop",
  "credHelpers": { "$REGION-docker.pkg.dev": "gcloud" }
}
EOF
fi

# The project's Python first.
case ":$PATH:" in *":$_spelling_root/.venv/bin:"*) ;; *) export PATH="$_spelling_root/.venv/bin:$PATH" ;; esac

unset _spelling_root

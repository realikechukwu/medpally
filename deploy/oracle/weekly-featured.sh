#!/bin/sh
# Monday's run: bring in the last papers of the week, pick the featured ones,
# and notify iPhones. Started by medpally-weekly-featured.timer.
#
# This lives here rather than only in GitHub Actions because Actions starts
# scheduled jobs hours late. weekly-featured.yml still runs as a fallback:
# --if-missing and the one-per-week record make the second run do nothing.
set -eu

script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

manage() {
  docker compose --env-file "$script_dir/.env" -f "$script_dir/compose.yaml" \
    exec -T web python manage.py "$@"
}

# Last week's papers are nearly all in already, so a failure here is not worth
# missing the notification for.
manage ingest_papers --no-summaries || echo "Ingestion failed; carrying on" >&2
manage summarise_papers || echo "Summaries failed; carrying on" >&2

manage select_featured --if-missing --explain
manage send_featured_notifications

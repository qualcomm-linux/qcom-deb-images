#!/bin/bash
# Copyright (c) Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
#
# TEMPORARY, together with the ci-testing entry in build-on-push.yml.
#
# Resolve the builds the ci-testing branch tests from
# .github/ci-testing-build-url (see there for the format), looking up the
# latest nightly build of each kernel pinned to "latest". Writes
# test_matrix and rebuild to $GITHUB_OUTPUT and a table of the builds to
# $GITHUB_STEP_SUMMARY. Run it from the top of the tree; to try it locally:
#
#   GITHUB_OUTPUT=/dev/null GITHUB_STEP_SUMMARY=/dev/stdout \
#       GH_TOKEN=$(gh auth token) .github/scripts/ci-testing-resolve-builds.sh

set -euo pipefail

PINNED_BUILD_FILE="${PINNED_BUILD_FILE:-.github/ci-testing-build-url}"
SUITES="${SUITES:-[\"trixie\",\"forky\"]}"
REPO="${REPO:-qualcomm-linux/qcom-deb-images}"
ARTIFACTS_URL="${ARTIFACTS_URL:-https://qli-prod-artifacts.qualcomm.com/qcom-prd-gh-artifacts}"

# gh api with retries: the jobs listing in particular returns 502 now and
# then, for a minute at a time. gh puts the error body on stdout, so print
# nothing there on failure, and log the error and how much of the token's
# rate limit is left instead, to tell why the call failed
TRIES=5
gh_api() {
    local try out err
    err=$(mktemp)
    for try in $(seq "${TRIES}"); do
        if out=$(gh api "$@" </dev/null 2>"${err}"); then
            rm -f "${err}"
            printf '%s\n' "${out}"
            return 0
        fi
        echo "::warning::gh api $1 failed (try ${try}/${TRIES}): $(tr '\n' ' ' <"${err}")" >&2
        gh api rate_limit --jq '"rate limit: \(.rate.remaining)/\(.rate.limit) left, resets at \(.rate.reset | todate)"' \
            </dev/null >&2 2>&1 || true
        [ "${try}" -lt "${TRIES}" ] && sleep $((try * 5))
    done
    rm -f "${err}"
    return 1
}

# print "<run id>-<attempt> <run url> <created at> <head sha> <event>" of
# the newest scheduled or manual run of a kernel's daily workflow on main
# whose build jobs (the kernel deb and the images) all succeeded; the
# LAVA half of the run may well be red, the images are still good.
# Returns 1 when none of the recent runs qualifies, 2 when the API
# fails, so a flaky call never silently falls back to an older build
latest_build() {
    local workflow="$1" runs run url created sha event jobs attempt
    # the API filters on one event only, so filter in jq: a manual run
    # builds what the nightly does, as none of the workflows take inputs
    runs=$(gh_api "repos/${REPO}/actions/workflows/${workflow}/runs?branch=main&per_page=20" \
        --jq '.workflow_runs[] | select(.event == "schedule" or .event == "workflow_dispatch")
            | [.id, .html_url, .created_at, .head_sha, .event] | @tsv') || return 2
    while IFS=$'\t' read -r run url created sha event; do
        # small pages: the default of 30 jobs fails with 502 less often
        # than 100, whose steps make for a slow response
        jobs=$(gh_api "repos/${REPO}/actions/runs/${run}/jobs" --paginate \
            --jq '.jobs[] | select(.name | test("(Build and upload images|build-linux-deb)$"))
                | {conclusion, run_attempt}') || return 2
        attempt=$(printf '%s' "${jobs}" | jq -s \
            'if length > 0 and all(.[]; .conclusion == "success")
             then (map(.run_attempt) | max) else empty end')
        if [[ "${attempt}" =~ ^[0-9]+$ ]]; then
            printf '%s-%s\t%s\t%s\t%s\t%s\n' "${run}" "${attempt}" "${url}" "${created}" "${sha}" "${event}"
            return 0
        fi
    done <<< "${runs}"
    return 1
}

ENTRIES='[]'
ROWS=''
if [ -f "${PINNED_BUILD_FILE}" ]; then
    while read -r KERNEL URL PIN_SUITES VARIANT _; do
        [ -n "${KERNEL}" ] || continue
        if [ -z "${URL}" ]; then
            echo "::error::${PINNED_BUILD_FILE}: ${KERNEL} has no URL"
            exit 1
        fi
        if ! yq -e ".\"${KERNEL}\"" .github/lava-boards.yml >/dev/null 2>&1; then
            echo "::error::${PINNED_BUILD_FILE}: ${KERNEL} is not a kernel in .github/lava-boards.yml"
            exit 1
        fi
        RUN_INFO=''
        if [ "${URL}" = latest ]; then
            # the workflow that builds each kernel every night
            case "${KERNEL}" in
                qcom-next)    WORKFLOW=build.yml ;;
                arduino)      WORKFLOW=linux-arduino.yml ;;
                linux-next)   WORKFLOW=linux-next.yml ;;
                debian)       WORKFLOW=build-debian.yml ;;
                mainline)     WORKFLOW=linux-mainline.yml ;;
                qcom-7.3)     WORKFLOW=linux-qcom-7.3.yml ;;
                qcom-laptops) WORKFLOW=linux-qcom-laptops.yml ;;
                *)
                    echo "::error::${PINNED_BUILD_FILE}: ${KERNEL} has no nightly workflow to take the latest build from, name a URL"
                    exit 1
                    ;;
            esac
            RC=0
            LATEST=$(latest_build "${WORKFLOW}") || RC=$?
            case "${RC}" in
                0) ;;
                1)
                    echo "::error::${PINNED_BUILD_FILE}: none of the last 20 runs of ${WORKFLOW} on main built its images, name a URL"
                    exit 1
                    ;;
                *)
                    echo "::error::${PINNED_BUILD_FILE}: the GitHub API failed looking up the latest ${WORKFLOW} build, try again"
                    exit 1
                    ;;
            esac
            IFS=$'\t' read -r BUILD RUN_URL CREATED SHA EVENT <<< "${LATEST}"
            URL="${ARTIFACTS_URL}/${REPO}/${BUILD}/"
            RUN_INFO="[${BUILD%-*}](${RUN_URL}), ${CREATED%%T*}, ${SHA:0:8}"
            [ "${EVENT}" = workflow_dispatch ] && RUN_INFO+=", manual"
            SOURCE=latest
        else
            case "${URL}" in
                https://*) ;;
                *)
                    echo "::error::${PINNED_BUILD_FILE}: ${KERNEL} must be 'latest' or an https:// URL, got '${URL}'"
                    exit 1
                    ;;
            esac
            BUILD=$(printf '%s' "${URL}" | sed 's|/*$||; s|.*/||')
            RUN_INFO="[${BUILD%-*}](https://github.com/${REPO}/actions/runs/${BUILD%-*})"
            SOURCE=pinned
        fi
        ROWS+="| ${KERNEL} | ${PIN_SUITES:-${SUITES//[\[\]\"]/}} | ${VARIANT:-console} | ${SOURCE} | ${RUN_INFO} | ${URL} |"$'\n'
        # the suites the build has images for, every suite unless
        # the line names some: not every daily workflow builds both
        ENTRY_SUITES="${SUITES}"
        if [ -n "${PIN_SUITES}" ]; then
            ENTRY_SUITES=$(printf '%s' "${PIN_SUITES}" | jq -Rc 'split(",")')
            if ! echo "${ENTRY_SUITES}" | jq -e --argjson known "${SUITES}" \
                'length > 0 and all(.[]; IN($known[]))' >/dev/null; then
                echo "::error::${PINNED_BUILD_FILE}: ${KERNEL} names unknown suites '${PIN_SUITES}', expected some of $(echo "${SUITES}" | jq -r 'join(",")')"
                exit 1
            fi
        fi
        ENTRIES=$(echo "${ENTRIES}" | jq -c --arg k "${KERNEL}" --arg u "${URL}" \
            --argjson s "${ENTRY_SUITES}" --arg v "${VARIANT}" '. + [$ARGS.named]')
    done < <(sed 's/#.*//' "${PINNED_BUILD_FILE}")
fi

if [ "$(echo "${ENTRIES}" | jq 'length')" -eq 0 ]; then
    # nothing pinned: build qcom-next and test what was just built,
    # which is what this workflow does on main
    echo "no build pinned in ${PINNED_BUILD_FILE}, building the images"
    echo "No build pinned: building and testing qcom-next from this commit." >> "$GITHUB_STEP_SUMMARY"
    ENTRIES='[{"k":"qcom-next","u":""}]'
    echo "rebuild=true" >> "$GITHUB_OUTPUT"
else
    echo "::notice::testing $(echo "${ENTRIES}" | jq -r '[.[].k] | join(", ")') against pinned builds, not rebuilding"
    echo "rebuild=false" >> "$GITHUB_OUTPUT"
    {
        echo "### Builds under test"
        echo
        echo "| Kernel | Suites | Variant | Source | Run, date, commit | Build URL |"
        echo "| --- | --- | --- | --- | --- | --- |"
        printf '%s' "${ROWS}"
    } >> "$GITHUB_STEP_SUMMARY"
fi

# one leg per kernel and suite; an entry with no suites of its own
# (the unpinned build) gets them all, and no variant is console.
# build is the <run id>-<attempt> the URL ends in, to name the leg
# by rather than the whole URL
MATRIX=$(echo "${ENTRIES}" | jq -c --argjson suites "${SUITES}" \
    '{include: [.[] as $e | ($e.s // $suites)[] as $s |
        {kernel: $e.k, url: $e.u, suite: $s, variant: ($e.v // ""),
         build: ($e.u | rtrimstr("/") | split("/") | last // "")}]}')
echo "${MATRIX}" | jq
echo "test_matrix=${MATRIX}" >> "$GITHUB_OUTPUT"

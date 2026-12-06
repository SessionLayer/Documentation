#!/usr/bin/env bash
#
# Run the Quickstart (docs/getting-started/quickstart.md) as written: every
# ```bash block, in order, in one shell session that starts in an empty
# directory, then check what each block printed against what the guide says it
# prints. A block this script has no check for fails the run, so a new step
# cannot ship untested.
#
# Step 1 clones this repository from GitHub. A `git` stand-in on PATH answers
# exactly that clone with a copy of this checkout, so the run exercises the
# guide and the compose files in front of you, not main's.
#
# The Control Plane and Gateway images are built before the guide starts, under
# the names compose gives them, so the guide's own `docker compose up` runs them
# unchanged. --artifacts chooses what goes into them:
#
#   release  cp.Dockerfile and gateway.Dockerfile as they are: the signed GitHub
#            Releases compose.yaml names, verified with cosign.
#   source   the same Dockerfiles around a jar and a binary you built
#            (--cp-jar, --gateway-bin). BuildKit replaces the Dockerfiles'
#            `fetch` stage with a directory holding them, so the runtime image,
#            paths and entrypoint stay exactly the released ones.
#
# Everything the run produces lands in --out: the extracted blocks, each
# block's stdout and stderr, and `docker compose logs`. The guide's last step
# removes the stack; when a run stops early, this script removes it after
# saving the logs.
#
# Usage:
#   scripts/run-quickstart.sh --artifacts release [--out DIR] [--timeout SECONDS]
#   scripts/run-quickstart.sh --artifacts source --cp-jar FILE --gateway-bin FILE \
#     [--out DIR] [--timeout SECONDS]
#
# Needs docker with the compose and buildx plugins, curl and jq, and no other
# compose project named sessionlayer-quickstart: the guide's teardown removes it.
set -euo pipefail

self="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")"
repo="$(cd "$(dirname "$self")/.." && pwd)"
guide="docs/getting-started/quickstart.md"
stack="examples/quickstart"

# The guide's ```bash blocks, numbered <step>.<n> by the "## <step>." heading
# they sit under. Adding, removing or moving a block means updating this list
# and qs_check below.
expected_blocks="1.1 1.2 2.1 2.2 3.1 4.1 5.1 6.1 6.2 7.1 8.1 8.2 8.3 8.4 8.5 9.1"

usage() {
  sed -n '/^# Usage:/,/^#$/p' "$self" | sed 's/^# \{0,1\}//' >&2
  exit 2
}

# --- The walk: runs as its own bash process, so the guide's variables live
# --- in a shell of their own. Everything here is prefixed qs_ to stay out of
# --- the guide's way.

qs_fail() {
  printf 'FAIL [block %s]: %s\n' "$qs_current" "$*" >&2
  exit 1
}

qs_file() { printf '%s/steps/%s.%s' "$qs_out" "$qs_current" "$1"; }

qs_stdout_is() {
  [ "$(cat "$(qs_file stdout)")" = "$1" ] || qs_fail "stdout is not exactly: $1"
}

qs_stdout_has() {
  grep -qF -- "$1" "$(qs_file stdout)" || qs_fail "stdout does not contain: $1"
}

qs_stderr_has() {
  grep -qF -- "$1" "$(qs_file stderr)" || qs_fail "stderr does not contain: $1"
}

# The guide's own variables a block must leave set, and not to jq's "null".
qs_set() {
  local qs_v
  for qs_v in "$@"; do
    [ -n "${!qs_v:-}" ] && [ "${!qs_v}" != null ] || qs_fail "\$$qs_v is empty or null"
  done
}

# jq -e over a file; the remaining arguments are passed to jq before the filter.
qs_jq() {
  local qs_what=$1 qs_input=$2
  shift 2
  jq -e "$@" "$qs_input" >/dev/null || qs_fail "$qs_what"
}

qs_check() {
  case "$1" in
    1.1)
      [ "$(basename "$PWD")" = quickstart ] && [ -f compose.yaml ] ||
        qs_fail "the shell is not in Documentation/examples/quickstart (it is in $PWD)"
      local qs_svc qs_img
      for qs_svc in postgres seaweedfs controlplane gateway web-01 client; do
        docker compose ps --status running --services | grep -qx "$qs_svc" ||
          qs_fail "service $qs_svc is not running"
      done
      [ "$(docker inspect -f '{{.State.ExitCode}}' "$(docker compose ps -a -q seed)")" = 0 ] ||
        qs_fail "the seed did not exit 0"
      while read -r qs_svc qs_img; do
        [ "$(docker inspect -f '{{.Image}}' "$(docker compose ps -q "$qs_svc")")" = "$qs_img" ] ||
          qs_fail "$qs_svc is not running the image this run prepared for it"
      done <"$qs_out/images.txt"
      ;;
    1.2) qs_stdout_has "outer SSH leg listening" ;;
    2.1)
      qs_set BOOT_CRED
      qs_stdout_is '{"status":"provisioned"}'
      ;;
    2.2) qs_set TOKEN ;;
    3.1)
      qs_set HOSTKEY NODE_ID
      case "$HOSTKEY" in "ssh-ed25519 "*) ;; *) qs_fail "\$HOSTKEY is not an ssh-ed25519 key: $HOSTKEY" ;; esac
      qs_stdout_is "node registered: $NODE_ID"
      ;;
    4.1)
      qs_jq "the rule is not quickstart-allow, allow, [deploy]" "$(qs_file stdout)" \
        '.name == "quickstart-allow" and .effect == "allow" and .principals == ["deploy"]'
      ;;
    5.1)
      qs_set FP
      case "$FP" in SHA256:*) ;; *) qs_fail "\$FP is not a SHA256 fingerprint: $FP" ;; esac
      qs_jq "the pin is not alice@example.com with an expiry" "$(qs_file stdout)" \
        '.identity == "alice@example.com" and (.expiresAt | type == "string")'
      ;;
    6.1)
      qs_stdout_is $'hello from web-01\ndeploy'
      qs_stderr_has "Warning: Permanently added '[gateway]:2222'"
      ;;
    6.2) qs_stdout_is "denied, as it should be" ;;
    7.1)
      qs_set TOKEN SESSION
      qs_jq "no authz.decision acted by the Gateway's UUID in the session's trail" "$(qs_file stdout)" -s \
        'any(.[]; .action == "authz.decision"
                  and (.actor | test("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")))'
      qs_jq "no recording.begin in the session's trail" "$(qs_file stdout)" -s \
        'any(.[]; .action == "recording.begin")'
      ;;
    8.1)
      qs_set REC URL
      case "$URL" in http://seaweedfs:8333/*) ;; *) qs_fail "\$URL does not point at seaweedfs:8333: $URL" ;; esac
      ;;
    8.2) qs_stdout_is "SLREC2" ;;
    8.3)
      # shellcheck disable=SC2016 # $rec is jq's
      qs_jq "recording.record.json is not the record of $REC" recording.record.json --arg rec "$REC" \
        '.id == $rec and (.sizeBytes | type == "number") and (.contentDigest | type == "string")'
      ;;
    8.4)
      qs_stderr_has "structure:    COMPLETE:"
      qs_stderr_has "authenticity: ANCHORED: the object matches the record's sizeBytes and contentDigest"
      qs_stderr_has "result:       COMPLETE and AUTHENTICATED against the operator-supplied Control Plane record"
      # docker compose build prints its progress on stdout when it has no
      # terminal; the block's own output is its last two lines.
      [ "$(tail -2 "$(qs_file stdout)")" = "$(head -2 session.cast)" ] ||
        qs_fail "stdout does not end with the first two lines of session.cast"
      head -1 session.cast >"$qs_out/steps/8.4.cast-header.json"
      # shellcheck disable=SC2016 # $s is jq's
      qs_jq "session.cast's header is not asciicast v2 for session $SESSION" "$qs_out/steps/8.4.cast-header.json" \
        --arg s "$SESSION" '.version == 2 and .sessionlayer.session_id == $s'
      sed -n 2p session.cast >"$qs_out/steps/8.4.cast-event.json"
      # shellcheck disable=SC2016 # the command as the guide's step 6 typed it
      qs_jq "session.cast's first event is not the command step 6 ran" "$qs_out/steps/8.4.cast-event.json" \
        '.[1] == "i" and (.[2] | contains("echo hello from $(hostname); id -un"))'
      ;;
    8.5) qs_stdout_has "hello from web-01" ;;
    9.1)
      [ ! -e recording.slrec ] && [ ! -e recording.record.json ] && [ ! -e session.cast ] ||
        qs_fail "the recording files are still there"
      [ -z "$(docker compose ps -a -q)" ] || qs_fail "containers are left after down -v"
      [ -z "$(docker volume ls -q --filter "label=com.docker.compose.project=$qs_project")" ] ||
        qs_fail "volumes are left after down -v"
      ;;
    *) qs_fail "this script has no check for this block; add one to qs_check" ;;
  esac
}

# Print a block's output; stderr only its tail, the whole of it is in --out.
qs_show() {
  echo "--- stdout"
  cat "$(qs_file stdout)"
  [ -z "$(tail -c 1 "$(qs_file stdout)")" ] || echo
  echo "--- stderr (last $1 lines; all of it in steps/$qs_current.stderr)"
  tail -n "$1" "$(qs_file stderr)"
}

# Keep the stack's logs current after every block: the guide's last block
# removes the stack, and a failed block may leave nothing else behind.
qs_snapshot() {
  [ -n "$(docker compose -p "$qs_project" ps -a -q 2>/dev/null)" ] || return 0
  docker compose -p "$qs_project" logs --no-color --timestamps >"$qs_out/compose.log" 2>&1 || true
  docker compose -p "$qs_project" ps -a >"$qs_out/compose-ps.txt" 2>&1 || true
}

# shellcheck disable=SC2329 # the walk's EXIT trap
qs_walk_exit() {
  local qs_rc=$1
  if [ -n "$qs_current" ] && [ "$qs_shown" != "$qs_current" ]; then
    qs_show 200
    printf 'FAIL [block %s]: exited %s\n' "$qs_current" "$qs_rc" >&2
  fi
  qs_snapshot
}

walk() {
  qs_out=$1
  qs_project=$2
  qs_current=""
  qs_shown=""
  # errexit and nounset, so a failing command or an unset variable stops the
  # walk at the block that has it. Not pipefail: a reader's shell has none, and
  # under it `until docker compose logs gateway | grep -q ...` would loop
  # forever once grep -q closes the pipe early.
  set -eu +o pipefail
  trap 'qs_walk_exit $?' EXIT
  PATH="$qs_out/shim:$PATH"
  cd "$qs_out/work"
  local qs_id qs_ids
  mapfile -t qs_ids <"$qs_out/blocks/index"
  for qs_id in "${qs_ids[@]}"; do
    qs_current=$qs_id
    printf '\n=== block %s (%s)\n' "$qs_id" "$(awk -F '\t' -v id="$qs_id" '$1 == id { print $2 }' "$qs_out/blocks/titles")"
    cat "$qs_out/blocks/$qs_id.sh"
    # shellcheck source=/dev/null
    . "$qs_out/blocks/$qs_id.sh" </dev/null >"$(qs_file stdout)" 2>"$(qs_file stderr)"
    qs_shown=$qs_id
    qs_show 40
    qs_snapshot
    qs_check "$qs_id"
    echo "PASS block $qs_id"
  done
  qs_current=""
  echo
  echo "PASS: every block of $guide ran and printed what the guide says"
}

if [ "${1:-}" = "--walk" ]; then
  walk "$2" "$3"
  exit 0
fi

# --- The runner.

artifacts=""
cp_jar=""
gateway_bin=""
out=""
timeout_s=1500
while [ $# -gt 0 ]; do
  case "$1" in
    --artifacts) artifacts=${2:-}; shift 2 ;;
    --cp-jar) cp_jar=${2:-}; shift 2 ;;
    --gateway-bin) gateway_bin=${2:-}; shift 2 ;;
    --out) out=${2:-}; shift 2 ;;
    --timeout) timeout_s=${2:-}; shift 2 ;;
    *) usage ;;
  esac
done
case "$artifacts" in
  release) [ -z "$cp_jar$gateway_bin" ] || usage ;;
  source)
    [ -f "$cp_jar" ] || { echo "--cp-jar: no such file: $cp_jar" >&2; exit 2; }
    [ -x "$gateway_bin" ] || { echo "--gateway-bin: not an executable file: $gateway_bin" >&2; exit 2; }
    ;;
  *) usage ;;
esac
for tool in docker jq curl timeout tar; do
  command -v "$tool" >/dev/null || { echo "missing required tool: $tool" >&2; exit 2; }
done

if [ -z "$out" ]; then
  out=$(mktemp -d "${TMPDIR:-/tmp}/quickstart-run.XXXXXX")
fi
mkdir -p "$out"
out=$(cd "$out" && pwd)
case "$out/" in
  "$repo"/*) echo "--out must be outside the checkout: step 1 copies the checkout" >&2; exit 2 ;;
esac
if [ -n "$(ls -A "$out")" ]; then
  echo "--out must be empty: $out" >&2
  exit 2
fi
mkdir -p "$out/blocks" "$out/steps" "$out/shim" "$out/work" "$out/images"

compose_file="$repo/$stack/compose.yaml"
project=$(docker compose -f "$compose_file" config --format json | jq -r .name)
if [ -n "$(docker ps -a -q --filter "label=com.docker.compose.project=$project")" ]; then
  echo "a compose project named $project already exists; the guide's teardown would remove it" >&2
  exit 2
fi

echo "==> extracting the bash blocks of $guide"
awk -v dir="$out/blocks" '
  function die(msg) { print FILENAME ":" NR ": " msg > "/dev/stderr"; bad = 1; exit 1 }
  inblock && /^```[[:space:]]*$/ { inblock = 0; close(file); next }
  inblock { print > file; next }
  /^```/ {
    lang = substr($0, 4); sub(/[[:space:]]+$/, "", lang)
    if (lang == "text") { intext = !intext; next }
    if (intext && lang == "") { intext = 0; next }
    if (lang != "bash") die("fence \"" $0 "\": the guide may only use bash and text blocks")
    if (step == "") die("a bash block outside a numbered \"## <n>.\" step")
    n++
    id = step "." n
    file = dir "/" id ".sh"
    print id >> (dir "/index")
    print id "\t" title >> (dir "/titles")
    inblock = 1
    next
  }
  intext { next }
  /^## / {
    step = ""; n = 0; title = substr($0, 4)
    if ($2 ~ /^[0-9]+\.$/) step = substr($2, 1, length($2) - 1)
  }
  END { if (!bad && (inblock || intext)) { print FILENAME ": unterminated fence" > "/dev/stderr"; exit 1 } }
' "$repo/$guide"
got_blocks=$(tr '\n' ' ' <"$out/blocks/index" | sed 's/ $//')
if [ "$got_blocks" != "$expected_blocks" ]; then
  echo "the guide's bash blocks are: $got_blocks" >&2
  echo "this script checks:          $expected_blocks" >&2
  echo "update expected_blocks and qs_check in $self" >&2
  exit 1
fi

cat >"$out/shim/git" <<EOF
#!/usr/bin/env bash
# The guide's step 1 clones SessionLayer/Documentation from GitHub; this run
# answers that one clone with a copy of the checkout under test instead.
set -euo pipefail
if [ "\$*" = "clone https://github.com/SessionLayer/Documentation.git" ]; then
  mkdir Documentation
  tar -C $(printf %q "$repo") --exclude=./.git -cf - . | tar -C Documentation -xf -
  exit 0
fi
echo "run-quickstart: the guide ran 'git \$*', which this run has no stand-in for" >&2
exit 1
EOF
chmod +x "$out/shim/git"

echo "==> building the Control Plane and Gateway images ($artifacts)"
build_files=(-f "$compose_file")
if [ "$artifacts" = source ]; then
  mkdir -p "$out/images/controlplane/dl" "$out/images/gateway/dl"
  cp "$cp_jar" "$out/images/controlplane/dl/controlplane-source.jar"
  cp "$gateway_bin" "$out/images/gateway/dl/sessionlayer-gateway"
  chmod 0755 "$out/images/gateway/dl/sessionlayer-gateway"
  # A named build context called `fetch` takes the place of the Dockerfiles'
  # `fetch` stage, which is then never built: the runtime stage copies the
  # artifacts from these directories instead of from the verified download.
  cat >"$out/images/compose.source.yaml" <<EOF
services:
  controlplane:
    build:
      args:
        CP_JAR_VERSION: source
      additional_contexts:
        fetch: $out/images/controlplane
  gateway:
    build:
      additional_contexts:
        fetch: $out/images/gateway
EOF
  build_files+=(-f "$out/images/compose.source.yaml")
  {
    echo "controlplane $(basename "$cp_jar") sha256:$(sha256sum "$cp_jar" | cut -d' ' -f1)"
    echo "gateway $(basename "$gateway_bin") sha256:$(sha256sum "$gateway_bin" | cut -d' ' -f1)"
  } >"$out/components.txt"
fi
docker compose "${build_files[@]}" build controlplane gateway
images=$(docker compose -f "$compose_file" config --images)
: >"$out/images.txt"
for svc in controlplane gateway; do
  grep -qx "$project-$svc" <<<"$images" || { echo "compose does not name the $svc image $project-$svc" >&2; exit 1; }
  echo "$svc $(docker image inspect -f '{{.Id}}' "$project-$svc")" >>"$out/images.txt"
done

# The sha256 of one file inside an image, read without running the image.
image_file_sha256() {
  local cid sum
  cid=$(docker create "$1")
  sum=$(docker cp "$cid:$2" - | tar -xOf - | sha256sum | cut -d' ' -f1)
  docker rm "$cid" >/dev/null
  echo "$sum"
}
if [ "$artifacts" = source ]; then
  for pair in "controlplane:/app/controlplane.jar:$cp_jar" "gateway:/usr/local/bin/sessionlayer-gateway:$gateway_bin"; do
    IFS=: read -r svc path file <<<"$pair"
    [ "$(image_file_sha256 "$project-$svc" "$path")" = "$(sha256sum "$file" | cut -d' ' -f1)" ] ||
      { echo "the $svc image's $path is not $file" >&2; exit 1; }
  done
fi

# shellcheck disable=SC2329 # the runner's EXIT trap
teardown() {
  if [ -n "$(docker compose -p "$project" ps -a -q 2>/dev/null)" ]; then
    docker compose -p "$project" logs --no-color --timestamps >"$out/compose.log" 2>&1 || true
    docker compose -p "$project" ps -a >"$out/compose-ps.txt" 2>&1 || true
    echo "==> the stack's last log lines (all of them in compose.log)"
    tail -n 80 "$out/compose.log"
    echo "==> removing the stack the guide left running"
    docker compose -f "$compose_file" --profile tools down -v --remove-orphans || true
  fi
}
trap teardown EXIT

echo "==> walking $guide (timeout ${timeout_s}s)"
rc=0
timeout --kill-after=30 "$timeout_s" bash "$self" --walk "$out" "$project" || rc=$?
if [ "$rc" = 124 ] || [ "$rc" = 137 ]; then
  echo "FAIL: the walk did not finish within ${timeout_s}s" >&2
fi
echo "==> outputs: $out"
exit "$rc"

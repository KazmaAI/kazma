# Sent after setup-engine.sh's key functions, as root in kazma-engine.
export LC_ALL=C DEBIAN_FRONTEND=noninteractive
exec 9</etc/apt
flock -n 9 || { echo "Engine maintenance already running" >&2; exit 1; }
packages=(docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin)
hold() {
  apt-mark hold "${packages[@]}" >/dev/null || return 1
  held=$(apt-mark showhold) || return 1
  for p in "${packages[@]}"; do grep -Fxq "$p" <<<"$held" || return 1; done
  echo PACKAGES_HELD
}
if [[ $1 == hold ]]; then hold; exit; fi

# Keep the check independent of system lists, caches and update hooks.
tmp=$(mktemp -d)
restore=0
cleanup() {
  status=$?
  trap '' INT TERM HUP
  if (( restore )); then hold || status=1; fi
  rm -rf "$tmp"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP
export GNUPGHOME="$tmp"
key=/etc/apt/keyrings/docker.asc
[[ $(kazma_key_fingerprints "$key") == "$DOCKER_KEY_FINGERPRINT" ]] ||
  { echo "Docker signing key missing or incorrect" >&2; exit 1; }
mkdir -p "$tmp/lists/partial" "$tmp/archives/partial"
echo "deb [arch=amd64 signed-by=$key] https://download.docker.com/linux/ubuntu noble stable" > "$tmp/docker.list"
echo 'Dir::Etc::Parts "-"; Dir::Etc::main "-";' > "$tmp/config"
export APT_CONFIG="$tmp/config"
opts=(-o Dir::Etc::sourcelist="$tmp/docker.list" -o Dir::Etc::sourceparts=-
      -o Dir::State::lists="$tmp/lists" -o Dir::Cache="$tmp" -o Dir::Cache::archives="$tmp/archives"
      -o Acquire::AllowRedirect=false -o APT::Update::Error-Mode=any)
apt-get "${opts[@]}" update -q >/dev/null
targets=()
for p in "${packages[@]}"; do
  installed=$(dpkg-query -W -f='${Version}' "$p")
  latest=$(apt-cache "${opts[@]}" madison "$p" | awk 'NR==1 {print $3}')
  [[ -n $latest ]] || { echo "No Docker release found for $p" >&2; exit 1; }
  case "$p" in docker-ce) label=Docker;; containerd.io) label=containerd;; *) label=$p;; esac
  echo "$label installed $installed newest $latest"
  if dpkg --compare-versions "$latest" gt "$installed"; then targets+=("$p=$latest"); fi
done
if (( ! ${#targets[@]} )); then echo CURRENT; exit 0; fi
if [[ $1 == versions ]]; then echo UPDATE_AVAILABLE; exit 0; fi
[[ $1 == upgrade ]]
# Only the requested archives can be installed. Refuse extra dependencies.
apt=(apt-get "${opts[@]}" --only-upgrade --no-remove --no-install-recommends install)
"${apt[@]}" -s "${targets[@]}" > "$tmp/plan"
awk '/^(Inst|Conf|Remv) / && $2 !~ /^(docker-ce|docker-ce-cli|containerd[.]io|docker-buildx-plugin|docker-compose-plugin)$/ {print; exit 1}' "$tmp/plan"
"${apt[@]}" -y --download-only --allow-change-held-packages "${targets[@]}"
restore=1
apt-mark unhold "${packages[@]}"
"${apt[@]}" -y --no-download "${targets[@]}"
for target in "${targets[@]}"; do
  [[ $(dpkg-query -W -f='${Status}=${Version}' "${target%%=*}") == "install ok installed=${target#*=}" ]]
done
hold
restore=0
systemctl restart docker.service
echo UPGRADED

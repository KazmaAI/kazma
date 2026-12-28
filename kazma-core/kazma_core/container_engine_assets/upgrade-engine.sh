# Under setup-engine.sh's lock. Keep a private signed snapshot across the idle check.
export LC_ALL=C DEBIAN_FRONTEND=noninteractive
packages=(docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin)
hold() { apt-mark hold "${packages[@]}" </dev/null >/dev/null; }
restore=0 keep=0
case $1 in
  download|install|recover|discard)
    [[ $2 =~ ^[0-9a-f]{32}$ ]]
    tmp=/var/cache/kazma-$2
    if [[ $1 == download ]]; then mkdir -m 700 "$tmp"; fi
    if [[ $1 == recover ]]; then
      if [[ -f $tmp/unheld ]]; then hold || echo "Could not restore holds. Run the package check." >&2; fi
      dpkg-query -W -f='${Package} ${Status} ${Version}\n' "${packages[@]}"
      exit
    fi
    if [[ $1 == discard ]]; then rm -rf "$tmp"; exit; fi;;
  *) tmp=$(mktemp -d);;
esac
cleanup() {
  status=$?
  trap '' INT TERM HUP
  if (( restore )); then hold || { status=1; keep=1; }; fi
  (( keep )) || rm -rf "$tmp"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP
[[ $1 == install ]] || mkdir -m 700 "$tmp/gnupg"
export GNUPGHOME="$tmp/gnupg"
key=/etc/apt/keyrings/docker.asc
[[ $(kazma_key_fingerprints "$key") == "$DOCKER_KEY_FINGERPRINT" ]] ||
  { echo "Docker signing key missing or incorrect" >&2; exit 1; }

# Let _apt reach its lists without exposing the directory listing.
chmod 711 "$tmp"
mkdir -p "$tmp/lists/partial" "$tmp/archives/partial"
echo "deb [arch=amd64 signed-by=$key] https://download.docker.com/linux/ubuntu noble stable" > "$tmp/docker.list"
echo 'Dir::Etc::Parts "-"; Dir::Etc::main "-";' > "$tmp/config"
export APT_CONFIG="$tmp/config"
opts=(-o Dir::Etc::sourcelist="$tmp/docker.list" -o Dir::Etc::sourceparts=-
      -o Dir::State::lists="$tmp/lists" -o Dir::Cache="$tmp" -o Dir::Cache::archives="$tmp/archives"
      -o Acquire::https::AllowRedirect=false -o Acquire::http::AllowRedirect=false -o APT::Update::Error-Mode=any)
[[ $1 == install ]] || apt-get "${opts[@]}" update -q </dev/null >/dev/null
holds=$(apt-mark showhold "${opts[@]}" </dev/null)
labels=(Docker "Docker CLI" containerd Buildx Compose)
result=CURRENT
repairs=()
installs=()
unheld=()
i=0
expected=() targets=() restart=0
for p in "${packages[@]}"; do
  latest=$(apt-cache "${opts[@]}" madison "$p" </dev/null | awk 'NR==1 {
    if ($5 != "https://download.docker.com/linux/ubuntu" || $6 != "noble/stable") {
      print "Wrong Docker source" > "/dev/stderr"; exit 1
    }
    print $3
  }')
  [[ -n $latest ]] || { echo "No Docker release found for $p" >&2; exit 1; }
  state=$(dpkg-query -W -f='${Status}=${Version}' "$p" 2>/dev/null) || state=
  version=${state#*=}
  version_after=$version
  case "${state%%=*}" in
    "hold ok installed"|"install ok installed")
      if dpkg --compare-versions "$latest" gt "$version"; then
        result=UPDATE_AVAILABLE version_after=$latest
        targets+=("$p=$latest")
        if (( i < 3 )); then restart=1; fi
      elif ! dpkg --compare-versions "$latest" le "$version"; then
        echo "Cannot compare $p version $latest" >&2; exit 1; fi;;
    ""|*" not-installed"|*" config-files")
      version="none (not installed)"
      installs+=("apt-get install $p");;
    *) version="$version (${state%%=*})"
      # dpkg finishes every package in its own order. One cut off while unpacking needs its files again.
      repairs=("dpkg --configure -a")
      if [[ $state == *" reinstreq "* || $state == *" half-installed="* ]]; then
        installs+=("apt-get install --reinstall $p"); fi;;
  esac
  expected+=("$p=$version_after")
  hold=held
  if ! grep -Fxq "$p" <<<"$holds"; then
    hold="not held"
    unheld+=("$p")
  fi
  echo "${labels[i]} installed $version, newest $latest, $hold"
  i=$((i+1))
done
repairs+=("${installs[@]}")
if (( ${#unheld[@]} )); then repairs+=("apt-mark hold ${unheld[*]}"); fi
if (( ${#repairs[@]} )); then
  echo "Repair during maintenance. Docker and its containers may restart. Run these commands separately:"
  printf 'wsl.exe -d kazma-engine -u root -- %s\n' "${repairs[@]}"
  echo REPAIR_NEEDED
  exit
fi
if [[ $1 == versions || $result == CURRENT ]]; then echo "$result"; exit; fi
if [[ $1 == preview ]]; then echo "PLAN $restart ${targets[*]}"; exit; fi
[[ ${*:3} == "${targets[*]}" ]] || { echo "Release changed. Check again." >&2; exit 1; }
apt=(apt-get)
apt+=("${opts[@]}" --only-upgrade --no-remove --no-install-recommends -o Dpkg::Options::=--force-confold install)
simulate() {
  "${apt[@]}" -s "${targets[@]}" </dev/null |
    awk -v targets="${targets[*]}" '
      BEGIN { n=split(targets,t," "); for(i=1;i<=n;i++){split(t[i],a,"="); want[a[1]]=a[2]} }
      /^Inst / && !($2 in want) { print "Additional package:", $2 > "/dev/stderr" }
      /^Inst / { if (!($2 in want) || $4 != "(" want[$2] || seen[$2]++) bad=1; count++ }
      /^Conf / && !($2 in want) { bad=1 }
      /^(Remv|Purg) / { bad=1 }
      END { exit (bad || count!=n) }'
}
simulate || { echo "Unsupported package changes. Nothing was changed. Wait for a compatible Docker release." >&2; exit 1; }
if [[ $1 == download ]]; then
  "${apt[@]}" -y --download-only --allow-change-held-packages "${targets[@]}" </dev/null >/dev/null
  keep=1; echo DOWNLOADED; exit
fi
[[ $1 == install ]]
# Parse the whole transaction before unholding, even if the pipe closes mid-script.
install_download() {
  touch "$tmp/unheld"; restore=1
  apt-mark unhold "${targets[@]%%=*}" </dev/null >/dev/null
  "${apt[@]}" -y --no-download "${targets[@]}" </dev/null >/dev/null
  hold; held=$(apt-mark showhold </dev/null)
  for p in "${packages[@]}"; do grep -Fxq "$p" <<<"$held"; done
  restore=0
  for t in "${expected[@]}"; do
    [[ $(dpkg-query -W -f='${Status}=${Version}' "${t%%=*}") == "hold ok installed=${t#*=}" ]]
  done
  if (( restart )); then systemctl restart docker.service </dev/null; fi
  echo UPGRADED
}
install_download

# Read-only report after setup-engine.sh's shared key and lock checks.
export LC_ALL=C
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
trap 'exit 130' INT TERM HUP
mkdir -m 700 "$tmp/gnupg"
export GNUPGHOME="$tmp/gnupg"
key=/etc/apt/keyrings/docker.asc
[[ $(kazma_key_fingerprints "$key") == "$DOCKER_KEY_FINGERPRINT" ]] ||
  { echo "Docker signing key missing or incorrect" >&2; exit 1; }

# Let _apt reach its lists without exposing the directory listing.
chmod 711 "$tmp"
mkdir -p "$tmp/lists/partial"
echo "deb [arch=amd64 signed-by=$key] https://download.docker.com/linux/ubuntu noble stable" > "$tmp/docker.list"
echo 'Dir::Etc::Parts "-"; Dir::Etc::main "-";' > "$tmp/config"
export APT_CONFIG="$tmp/config"
opts=(-o Dir::Etc::sourcelist="$tmp/docker.list" -o Dir::Etc::sourceparts=-
      -o Dir::State::lists="$tmp/lists" -o Dir::Cache="$tmp"
      -o Acquire::https::AllowRedirect=false -o Acquire::http::AllowRedirect=false -o APT::Update::Error-Mode=any)
apt-get "${opts[@]}" update -q </dev/null >/dev/null
holds=$(apt-mark showhold "${opts[@]}" </dev/null)
labels=(Docker "Docker CLI" containerd Buildx Compose)
result=CURRENT
repairs=()
installs=()
unheld=()
i=0
for p in docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin; do
  latest=$(apt-cache "${opts[@]}" madison "$p" </dev/null | awk 'NR==1 {print $3}')
  [[ -n $latest ]] || { echo "No Docker release found for $p" >&2; exit 1; }
  state=$(dpkg-query -W -f='${Status}=${Version}' "$p" 2>/dev/null) || state=
  version=${state#*=}
  case "${state%%=*}" in
    "hold ok installed"|"install ok installed")
      if dpkg --compare-versions "$latest" gt "$version"; then result=UPDATE_AVAILABLE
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
else
  echo "$result"
fi

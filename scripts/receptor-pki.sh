#!/usr/bin/env bash
# Generate the PKI for Diffplane's Receptor mesh.
#
#   scripts/receptor-pki.sh OUT_DIR --controller-dns NAME [--controller-dns NAME ...] \
#       [--node FQDN ...] [--ca-name NAME]
#
# Writes into OUT_DIR:
#   ca.crt / ca.key                    mesh CA
#   work-private.pem / work-public.pem work signing: the controller signs, nodes verify
#   diffplane-controller.crt / .key     the controller; DNS names from --controller-dns
#                                      (its Service name, <release fullname>-receptor)
#   diffplane-app.crt / .key            client certificate the app's receptorctl presents
#   nodes/<fqdn>.crt / .key            only with --node. Normally Diffplane issues node
#                                      certificates itself (install bundles, like AWX).
#   secrets/diffplane-receptor-{ca,client,controller}.json
#                                      the three secrets the helm chart reads
#                                      (receptor.secrets), one per consumer, keyed as it
#                                      expects -- for AWS Secrets Manager (provider aws)
#
# Load them into Kubernetes Secrets (provider kubernetes; the commands are printed at
# the end) or a secret store, then delete OUT_DIR or keep it offline: ca.key and
# work-private.pem are the keys to every node.
#
# Re-running with an existing OUT_DIR adds certificates for nodes it does not have yet,
# signed by the CA already there. Needs `receptor` and `openssl`; without a local
# receptor the script runs itself in the diffplane-receptor image ($RECEPTOR_IMAGE).
set -euo pipefail

usage() { sed -n '2,26p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }

[[ $# -ge 1 ]] || usage 1
[[ $1 == -h || $1 == --help ]] && usage 0
OUT=$1; shift
NODES=(); CONTROLLER_DNS=(); CA_NAME="Diffplane Receptor CA"
while [[ $# -gt 0 ]]; do
  case $1 in
    --node) NODES+=("$2"); shift 2 ;;
    --controller-dns) CONTROLLER_DNS+=("$2"); shift 2 ;;
    --ca-name) CA_NAME=$2; shift 2 ;;
    -h|--help) usage 0 ;;
    *) echo "unknown argument: $1" >&2; usage 1 ;;
  esac
done

if ! command -v receptor >/dev/null; then
  IMAGE=${RECEPTOR_IMAGE:-ghcr.io/diffplane/receptor:latest}
  mkdir -p "$OUT"
  OUT_ABS=$(cd "$OUT" && pwd)
  args=(/pki)
  for n in "${NODES[@]}"; do args+=(--node "$n"); done
  for d in "${CONTROLLER_DNS[@]}"; do args+=(--controller-dns "$d"); done
  args+=(--ca-name "$CA_NAME")
  exec docker run --rm --user "$(id -u):$(id -g)" -v "$OUT_ABS:/pki" -e PKI_OUT_HOST="$OUT_ABS" \
       --entrypoint /usr/local/bin/receptor-pki.sh "$IMAGE" "${args[@]}"
fi

umask 077
mkdir -p "$OUT/nodes"
cd "$OUT"

if [[ ! -f ca.crt ]]; then
  echo "Creating CA: $CA_NAME"
  receptor --cert-init commonname="$CA_NAME" bits=4096 notafter="$(date -u -d '+10 years' +%Y-%m-%dT%H:%M:%SZ)" \
           outcert=ca.crt outkey=ca.key
fi
[[ -f ca.key ]] || { echo "ca.crt exists but ca.key is missing; cannot sign" >&2; exit 1; }

if [[ ! -f work-private.pem ]]; then
  echo "Creating work signing key pair"
  openssl genrsa -out work-private.pem 4096 2>/dev/null
  openssl rsa -in work-private.pem -pubout -out work-public.pem 2>/dev/null
fi

# issue NAME DIR [dnsname...]: certificate with receptor node ID NAME
issue() {
  local name=$1 dir=$2; shift 2
  [[ -f $dir/$name.crt ]] && { echo "exists: $dir/$name.crt"; return; }
  local dns=()
  for d in "$@"; do dns+=("dnsname=$d"); done
  echo "Issuing $dir/$name.crt"
  receptor --cert-makereq bits=2048 commonname="$name" nodeid="$name" "${dns[@]}" \
           outreq="$dir/$name.csr" outkey="$dir/$name.key"
  receptor --cert-signreq req="$dir/$name.csr" cacert=ca.crt cakey=ca.key \
           notafter="$(date -u -d '+5 years' +%Y-%m-%dT%H:%M:%SZ)" \
           outcert="$dir/$name.crt" verify=yes
  rm -f "$dir/$name.csr"
}

for n in "${NODES[@]}"; do issue "$n" nodes "$n"; done
issue diffplane-controller . "${CONTROLLER_DNS[@]}"
issue diffplane-app .

# Secret documents; keys as in deploy/helm/diffplane/templates/_helpers.tpl receptorFileMap.
mkdir -p secrets
python3 - <<'PY'
import json
def doc(name, files):
    data = {key: open(path).read() for key, path in files.items()}
    with open(f"secrets/{name}.json", "w") as f:
        json.dump(data, f, indent=2)
doc("diffplane-receptor-ca", {"ca_crt": "ca.crt", "ca_key": "ca.key", "work_public_pem": "work-public.pem"})
doc("diffplane-receptor-client", {"ca_crt": "ca.crt", "client_crt": "diffplane-app.crt", "client_key": "diffplane-app.key"})
doc("diffplane-receptor-controller", {"ca_crt": "ca.crt", "controller_crt": "diffplane-controller.crt",
                                     "controller_key": "diffplane-controller.key", "work_private_pem": "work-private.pem"})
PY
chmod 0600 secrets/*.json

chmod 0644 ./*.crt nodes/*.crt work-public.pem 2>/dev/null || true
echo
echo "Done. Expiry:"
for c in ca.crt diffplane-controller.crt diffplane-app.crt nodes/*.crt; do
  [[ -f $c ]] && printf '  %-55s %s\n' "$c" "$(openssl x509 -in "$c" -noout -enddate | cut -d= -f2)"
done
cat <<EOF

Kubernetes Secrets (receptor.secrets.provider=kubernetes), in the release namespace:
  kubectl create secret generic diffplane-receptor-ca \\
    --from-file=ca_crt=ca.crt --from-file=ca_key=ca.key --from-file=work_public_pem=work-public.pem
  kubectl create secret generic diffplane-receptor-client \\
    --from-file=ca_crt=ca.crt --from-file=client_crt=diffplane-app.crt --from-file=client_key=diffplane-app.key
  kubectl create secret generic diffplane-receptor-controller \\
    --from-file=ca_crt=ca.crt --from-file=controller_crt=diffplane-controller.crt \\
    --from-file=controller_key=diffplane-controller.key --from-file=work_private_pem=work-private.pem
(run in ${PKI_OUT_HOST:-$OUT}). For AWS Secrets Manager (provider aws), store
secrets/diffplane-receptor-*.json as three secrets instead.
EOF

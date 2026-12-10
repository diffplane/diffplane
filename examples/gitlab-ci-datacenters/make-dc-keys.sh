#!/bin/sh
# One SSH key per datacenter, for the Diffplane executor in that datacenter.
#
#   ./make-dc-keys.sh [dir] [datacenters...]      default: ./demo/keys dc1 dc2
#
# The private key of dcN goes ONLY to the Receptor node (or Terraform executor) in dcN.
# The public key goes into authorized_keys of the deploy user on dcN's hosts -- and
# nowhere else, so a node can reach its own datacenter and no other. Neither key goes
# into GitLab: no CI/CD variable, no runner. That is what makes Diffplane the only way
# a change reaches a datacenter.
#
# For production, generate the keys where they will live (or in Vault) and copy only
# the public halves out; this script is for the local demo and for trying it out.
set -eu
dir=${1:-"$(dirname "$0")/demo/keys"}
[ $# -gt 0 ] && shift
[ $# -eq 0 ] && set -- dc1 dc2
umask 077
mkdir -p "$dir"
for dc in "$@"; do
    mkdir -p "$dir/$dc"
    if [ -f "$dir/$dc/id_ed25519" ]; then
        echo "$dc: key exists, keeping it ($dir/$dc/id_ed25519)"
    else
        ssh-keygen -q -t ed25519 -N "" -C "diffplane-executor@$dc" -f "$dir/$dc/id_ed25519"
        echo "$dc: created $dir/$dc/id_ed25519"
    fi
    chmod 644 "$dir/$dc/id_ed25519.pub"
    printf '  public key for %s hosts: %s\n' "$dc" "$(cat "$dir/$dc/id_ed25519.pub")"
done

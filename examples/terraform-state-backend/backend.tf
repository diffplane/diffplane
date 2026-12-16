# State kept by Diffplane (tfstate_backend plugin), through Terraform's built-in
# http backend.
#
# The block is left empty on purpose: the address and credentials come from the
# environment, so the same configuration works
#   * on a laptop or in a plan job, at the workspace's whole-state address, and
#   * in an apply job, at a transaction's own address,
# without `init -reconfigure` and without a secret in the repository:
#
#   TF_HTTP_ADDRESS         https://diffplane.example.com/api/plugins/tfstate_backend/tf/<workspace>
#   TF_HTTP_LOCK_ADDRESS    the same
#   TF_HTTP_UNLOCK_ADDRESS  the same
#   TF_HTTP_USERNAME        tfb_...   (a backend token's id, or a transaction's)
#   TF_HTTP_PASSWORD        its secret
#
# Leave lock_method / unlock_method / update_method at their defaults
# (LOCK / UNLOCK / POST): that is what Diffplane implements.
terraform {
  backend "http" {}
}

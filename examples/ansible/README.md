# Ansible Integration Testing

Sample playbook, role and Receptor wrapper for testing Diffplane with Receptor
(see [docs/RECEPTOR_INTEGRATION.md](../../docs/RECEPTOR_INTEGRATION.md)). In docker
compose this directory is mounted at `/app/ansible` on `receptor-node-01` and at
`/app/examples/ansible` in the app (`ANSIBLE_PLAYBOOK_DIR`, `ANSIBLE_INVENTORY_DIR`).

## Structure

```
examples/ansible/
├── ansible_runner_wrapper.py  # Receptor work command for the "ansible-runner" work type
├── deploy-change.yml          # Sample playbook
├── inventory/
│   └── hosts                  # Inventory
└── roles/
    └── test-deployment/       # Sample role
        └── tasks/
            └── main.yml
```

`ansible_runner_wrapper.py` is what `receptor.conf` runs for every unit Diffplane
submits. It handles two forms of parameters:

* `source=archive job_b64=...` (repository deploy settings): extracts the repository
  archive streamed on stdin and runs the playbook with `ansible-runner`, or a Taskfile
  task with `task`; captures facts before and after when the job asks for it.
* `playbook=... inventory=... extravars=...` (manual flow): maps
  `/app/examples/ansible/` to `/app/ansible/`, copies the playbook, `roles/` and
  `inventory/` from `/app/ansible` into a temporary directory and runs
  `ansible-runner run` there. The `inventory=` parameter is not used: ansible-runner
  takes the copied `/app/ansible/inventory` directory.

## Usage

### Manual Testing

`deploy-change.yml` requires `change_id` and `deployment_id`, targets
`target_hosts` (default `localhost`) and uses `become`.

```bash
ansible-playbook -i inventory/hosts deploy-change.yml \
  -e "change_id=CHG-001" \
  -e "deployment_id=DEP-001" \
  -e "environment=development" \
  -e "target_hosts=localhost"
```

### Via Diffplane

For a repository without deploy settings, the change declares the run when it is
submitted, in `payload.deploy`, with the playbook relative to `ANSIBLE_PLAYBOOK_DIR`:

```json
{"deploy": {"playbook": "deploy-change.yml",
            "extra_vars": {"change_id": "CHG-001", "deployment_id": "DEP-001"}}}
```

After approval, **Deploy Change** on the change runs it on `RECEPTOR_NODE_ID`.

### Via Receptor

Submit the same way Diffplane's manual flow does:

```bash
docker compose exec receptor-node-01 receptorctl --socket /tmp/receptor.sock \
  work submit --node receptor-node-01 --no-payload ansible-runner -- \
  playbook=/app/ansible/deploy-change.yml \
  'extravars={"change_id":"CHG-001","deployment_id":"DEP-001"}'
```

## Extending

Add your own roles in the `roles/` directory and include them in `deploy-change.yml`.

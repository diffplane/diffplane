# Ansible Integration Testing

This directory contains sample Ansible playbooks and roles for testing the Diffplane + Receptor integration.

## Structure

```
examples/ansible/
├── deploy-change.yml          # Main playbook called by Diffplane
├── inventory/
│   └── hosts                  # Inventory file with target hosts
└── roles/
    └── test-deployment/       # Sample deployment role
        └── tasks/
            └── main.yml       # Role tasks
```

## Usage

### Manual Testing

Run the playbook manually:

```bash
ansible-playbook -i inventory/hosts deploy-change.yml \
  -e "change_id=CHG-001" \
  -e "deployment_id=DEP-001" \
  -e "environment=development" \
  -e "target_hosts=localhost"
```

### Via Diffplane

1. Create a change in Diffplane
2. Click "Deploy Change" button
3. Configure deployment:
   - Playbook: `/app/examples/ansible/deploy-change.yml`
   - Inventory: `/app/examples/ansible/inventory/hosts`
   - Environment: `development`
   - Extra vars: Any additional variables as JSON

### Via Receptor

Submit via receptorctl:

```bash
receptorctl --socket /tmp/receptor.sock work submit \
  --node vericontroller \
  --payload 'ansible-playbook -i /app/examples/ansible/inventory/hosts /app/examples/ansible/deploy-change.yml -e change_id=CHG-001 -e deployment_id=DEP-001'
```

## Extending

Add your own roles in the `roles/` directory and include them in `deploy-change.yml`.

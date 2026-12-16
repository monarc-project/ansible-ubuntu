#!/bin/bash

# Launch the ansible playbook when necessary.
# Launch this file with cron (as the user 'ansible')

if [ $# -lt 3 ]
  then
    echo "Three arguments are required. Usage:"
    echo "./update.sh PLAYBOOK_PATH BO_ADDRESS ANSIBLE_PATH [PYTHON_PATH] [ANSIBLE_ARGS...]"
    exit 1
fi

# python is sneaky
export PYTHONUNBUFFERED=1

PLAYBOOK_PATH=$1
BO_ADDRESS=$2
ANSIBLE_PATH=$3
shift 3

if [ $# -gt 0 ] && [[ "$1" != -* ]]
  then
    PYTHON_PATH=$1
    shift
  else
    PYTHON_PATH=$(command -v python3)
fi

cd "$PLAYBOOK_PATH"

echo "Executes ansible inventory migrations..."
# backup the inventory (only one backup per day)
#tar cfz ../inventory/$(date +%Y-%m-%d)-backup-inventory.tar.gz ../inventory/host_vars
# executes the migrations
"$PYTHON_PATH" ./migrations/001-add_stats_token_to_inventory.py ../inventory

echo "Updating ansible inventory..."
ssh "ansible@$BO_ADDRESS" sudo -u www-data /usr/local/bin/new_monarc_clients.sh | "$PYTHON_PATH" ./add_inventory.py ../inventory/
ssh "ansible@$BO_ADDRESS" sudo -u www-data /usr/local/bin/del_monarc_clients.sh | "$PYTHON_PATH" ./del_inventory.py ../inventory/

echo "Running ansible..."
MONARC_ANSIBLE_PLAYBOOK="$ANSIBLE_PATH" bash ./deploy.sh --diff -i ../inventory/ --user ansible "$@"

echo "Running ansible cleanup..."
$ANSIBLE_PATH --diff -i ../inventory/cleanup/ monarc-cleanup.yaml --user ansible

echo "Update the deleted clients if necessary..."
$PYTHON_PATH ./update_cleanup_inventory.py ../inventory/cleanup/

echo "Synchronizing templates of deliveries..."
"$PYTHON_PATH" ./list_inventory.py ../inventory/ | xargs -n2 ./update_deliveries.sh "$BO_ADDRESS"

#! /bin/sh
# Open psql on the ArmoniK PostgreSQL database (CloudNativePG), from a
# temporary pod in the cluster. Credentials come from the CloudNativePG app
# Secret, as the control plane uses them.
#
# usage: access-postgresql-from-kubernetes-as-user.sh            interactive psql
#        access-postgresql-from-kubernetes-as-user.sh '<SQL>'    run SQL and exit
#        access-postgresql-from-kubernetes-as-user.sh < file.sql

set -e

NAMESPACE=${NAMESPACE:-armonik}
POSTGRES_SECRET=${POSTGRES_SECRET:-armonik-postgresql-app}
POSTGRES_IMAGE=${POSTGRES_IMAGE:-postgres:18}
POD=psqlclient-$$   # unique: several sessions can run at once

if [ -z "$1" ] && [ -t 0 ]; then
  cat <<EOF
Connect to PostgreSQL inside the cluster.
Namespace:  $NAMESPACE
Secret:     $POSTGRES_SECRET

Example queries:
  \dt
  \d tasks
  SELECT task_id, status, options_partition_id FROM tasks LIMIT 3;
  SELECT * FROM tasks WHERE session_id = '<id>';
  SELECT * FROM tasks WHERE session_id = '<id>' AND '<id>' = ANY(expected_output_ids);
  SELECT status, count(*) FROM tasks GROUP BY status;
  SELECT u.username, array_agg(r.role_name) FROM user_data u
    JOIN role_data r ON r.role_id = ANY(u.roles) GROUP BY 1;

Docs: https://www.postgresql.org/docs/current/app-psql.html
EOF
  KFLAGS=-it
  TTY=true
else
  # SQL on stdin: psql reads it, then exits at end of input.
  KFLAGS=-i
  TTY=false
fi

run() {
  # $(POSTGRES_URI) in args is expanded by Kubernetes from the env.
  kubectl run $KFLAGS --rm -q -n "$NAMESPACE" "$POD" \
    --image="$POSTGRES_IMAGE" \
    --restart=Never \
    --overrides='
{
  "apiVersion": "v1",
  "kind": "Pod",
  "metadata": { "name": "'"$POD"'", "namespace": "'"$NAMESPACE"'" },
  "spec": {
    "containers": [{
      "name": "psql",
      "image": "'"$POSTGRES_IMAGE"'",
      "stdin": true,
      "stdinOnce": true,
      "tty": '"$TTY"',
      "command": ["psql"],
      "args": ["$(POSTGRES_URI)"],
      "env": [{
        "name": "POSTGRES_URI",
        "valueFrom": { "secretKeyRef": { "name": "'"$POSTGRES_SECRET"'", "key": "uri" } }
      }]
    }],
    "restartPolicy": "Never"
  }
}'
}

if [ -n "$1" ]; then
  printf '%s\n' "$1" | run
else
  run
fi

"""prod-guard: the read-only `kubectl exec` allow route (issue #23).

An allowed exec is no finding and is logged as `exec-allowed`; everything else
keeps the `prod-exec` finding (denied once `exec_enforce_from` is past).
"""

import importlib.util
import os
import time
import unittest
from unittest import mock

from test_guards import HOOKS, PAST, TODAY, HookCase


def _remote_is_rare(cmd):
    """True when the kubectl exec remote script (after `--`) is a #74 rare construct."""
    import shlex
    import sys
    sys.path.insert(0, os.path.join(HOOKS, "lib"))
    import shellparse
    argv = shlex.split(cmd)
    if "--" not in argv:
        return False
    remote = argv[argv.index("--") + 1:]
    try:
        shellparse.all_commands(" ".join(shlex.quote(a) for a in remote))
    except shellparse.RareConstruct:
        return True
    except ValueError:
        return False
    return False

K = "kubectl --context gke_x_prodcluster"
AM = "amtool --alertmanager.url=http://localhost:9093"

ALLOW = [
    # PR #78 round 4: hyphenated connection values (round 3 false deny)
    K + " exec db-0 -- mysql -h mysql-db -e \"select 1\"",
    K + " exec db-0 -- mariadb -D my-app -e \"show tables\"",
    K + " exec db-0 -- psql -h pg-primary -U app -d my-app -c \"select 1\"",
    K + " exec db-0 -- sh -c 'mysql -h mysql-db -D \"${MYSQL_DATABASE:-my-app}\" -e \"select 1\"'",
    K + " exec db-0 -- sh -c 'psql -h pg-primary -U \"${POSTGRES_USER:-app}\" -c \"select 1\"'",
    # observed hits (recs 42-45, 46, 147) and siblings
    K + " -n monitoring exec alertmanager-0 -c alertmanager -- " + AM + " silence query 2>&1 | head -20",
    K + " -n monitoring exec $P -c alertmanager -- " + AM
    + " alert query alertname=KubeJobFailed -o extended 2>&1 | grep -o 'namespace=\"[^\"]*\"' | paste - -",
    K + " -n monitoring exec $P -c alertmanager -- " + AM + " alert query -o extended",
    "P=alertmanager-monitoring-kube-prometheus-alertmanager-0; " + K + " -n monitoring exec $P -c alertmanager -- "
    + AM + " alert query -o extended 2>&1 | head",
    K + " -n monitoring exec prometheus-0 -- wget -qO- http://localhost:9090/api/v1/alerts",
    K + " -n monitoring exec prometheus-0 -- curl -s http://localhost:9090/api/v1/query?query=up",
    K + " -n navidad exec navidad-db-abc -- sh -c 'psql -U \"${POSTGRES_USER:-navidad}\" "
    "-d \"${POSTGRES_DB:-navidad}\" -At -c \"select first_name||'\"' '\"'||last_name, attends_lunch "
    "from navidad.rsvp order by attends_lunch desc, first_name\"' 2>&1",
    K + " exec db-0 -- psql -c \"select count(*) from t\"",
    K + " exec db-0 -- mysql -e \"show tables\"",
    K + " exec db-0 -- ls -l /app",
    K + " -n a exec -c c pod -- df -h",
    "kubectl -n a exec deploy/x --context gke_x_prodcluster -- date",
    # more allowed forms
    K + " exec db-0 -- psql -h db -U app -d app -At -c '\\dt'",
    K + " exec pod -- amtool config routes show",
    K + " exec pod -- sh -c 'amtool silence query; amtool alert query | head -5'",
    K + " exec -t pod -- ls /tmp",
    K + " exec pod -- curl -sS http://prom.monitoring.svc.cluster.local:9090/-/healthy",
    K + " exec p -- /usr/bin/curl http://localhost/a?b",
    K + " exec p -- /bin/wget -qO- http://localhost/a?b",
    # wrappers around kubectl
    "export PATH=/opt/bin:$PATH; " + K + " -n a exec p -- uptime",
    "timeout 20 " + K + " -n a exec p -- uptime",
    "timeout 20 " + K + " exec p -- curl http://localhost/a?b",
    K + " exec p -- busybox wget -qO- http://localhost/a?b",
    "k --context gke_x_prodcluster -n a exec p -- uptime",
    # fix round 2: still allowed
    K + " exec p -- busybox ls",
    K + " exec p -- /bin/busybox ls",
    K + " exec p -- ps aux",
    K + " exec p -- ps -ef",
    K + " exec p -- amtool alert query alertname=KubeJobFailed",
    "P=alertmanager-0; " + K + " exec $P -- ls",
    # round 1: quoted SQL is data, never scanned by the line gate (false denies on main)
    K + " exec db-0 -- psql -c \"select now()\"",
    K + " exec db-0 -- psql -c \"select version()\"",
    K + " exec db-0 -- psql -c \"select * from t where id=(select max(id) from t)\"",
    K + " exec db-0 -- psql -c \"select id, hash from blocks\"",
    K + " exec db-0 -- psql -c \"select tags[1]='x' from t\"",
    # round 1: literal assignments of the safe charset, plain ${NAME}, quoted single literal
    "P=pod-0; " + K + " exec ${P} -- ls",
    "NS=monitoring; P='alertmanager-0'; " + K + " -n $NS exec $P -- ls",
    "export PATH=$PATH:/opt/bin; " + K + " exec p -- uptime",
    "echo ---; " + K + " exec p -- uptime; echo ---",
    K + " exec p -- ls 2>&1 | sort -u | wc -l",
    K + " exec p -- ls\n" + K + " exec p -- date",
]

DENY = [
    # observed writes and opaque scripts (recs 67, 142-145, 85-94, 139-143)
    K + " -n n8n exec n8n-abc -- node -e 'fetch(\"https://api.hubapi.com/x\",{method:\"PATCH\",body:\"{}\"})'",
    K + " -n cowtrol-api exec api-abc -- python -c 'from sqlalchemy import text\n"
    "with engine.begin() as c: c.execute(text(\"update worker set phone=:p where id=1\"))'",
    K + " exec -n budget deploy/budget -- node -e 'const s=postgres(process.env.DATABASE_URL);"
    "(async()=>{await s`begin read only`;console.log(await s`select 1`)})()'",
    K + " -n cowtrol-api exec api-abc -- python -c 'from sqlalchemy import text\n"
    "with engine.connect() as c: print(list(c.execute(text(\"select id from worker\"))))'",
    # amtool
    K + " exec p -- amtool silence add alertname=X",
    K + " exec p -- amtool silence expire abc",
    K + " exec p -- amtool alert add x",
    K + " exec p -- amtool silence import f.json",
    K + " exec p -- amtool --alertmanager.url=http://am.example.com:9093 silence query",
    K + " exec p -- amtool --alertmanager.url=http://localhost@evil.example.com silence query",
    K + " exec p -- amtool config routes test a=b",
    K + " exec p -- amtool",
    K + " exec p -- amtool silence query --unknown",
    # wget / curl
    K + " exec p -- wget --post-data=x http://localhost:9090/",
    K + " exec p -- wget -qO- http://external.example/",
    K + " exec p -- wget -q http://localhost:9090/",
    K + " exec p -- curl -X POST http://localhost:9090/-/reload",
    K + " exec p -- curl -s -d x http://localhost/",
    K + " exec p -- curl -s -o /tmp/x http://localhost/",
    K + " exec p -- curl -sL http://localhost/",
    K + " exec p -- curl -s http://localhost:9090/api/v1/admin/tsdb/delete_series",
    K + " exec p -- curl -s http://localhost/-/%72eload",
    K + " exec p -- curl -s -H 'X-HTTP-Method-Override: DELETE' http://localhost/x",
    K + " exec p -- curl -s http://localhost@evil.example.com/",
    K + " exec p -- wget -qO- \"http://localhost/$X\"",
    # psql / mysql
    K + " exec p -- psql -c \"delete from t\"",
    K + " exec p -- psql -c \"select 1; drop table t\"",
    K + " exec p -- psql -f /nonexistent.sql",
    K + " exec p -- psql -c '\\i x.sql'",
    K + " exec p -- psql -c '\\! id'",
    K + " exec p -- psql -c \"select * into t2 from t\"",
    K + " exec p -- psql -c \"select pg_terminate_backend(1)\"",
    K + " exec p -- psql -c \"select nextval('s')\"",
    K + " exec p -- psql -c \"select * from t for update\"",
    K + " exec p -- psql -c \"with d as (delete from t returning *) select * from d\"",
    K + " exec p -- psql -c \"set session characteristics as transaction read write; select 1\"",
    K + " exec p -- psql -c \"select 1\" -c \"select 2\"",
    K + " exec p -- psql -o /tmp/out -c \"select 1\"",
    K + " exec p -- mysql -e \"update t set a=1\"",
    K + " exec p -- psql",
    K + " exec p -- psql < /tmp/x.sql",
    K + " exec p -- psql -h \"$H\" -c \"select 1\"",
    # stdin and shells
    K + " exec -i db-0 -- psql -c \"select 1\"",
    K + " exec -it pod -- sh",
    K + " exec -ti pod -- ls",
    K + " exec --stdin pod -- ls",
    "cat q.sql | " + K + " exec -i db-0 -- psql",
    "echo select | " + K + " exec p -- psql -c \"select 1\"",
    K + " exec p -- psql <<< 'select 1'",
    K + " exec pod -- sh -c 'ls > /tmp/x'",
    K + " exec pod -- sh -c 'ls; rm -rf /x'",
    K + " exec pod -- sh -c 'ls $(whoami)'",
    K + " exec pod -- sh -c 'ls `whoami`'",
    K + " exec pod -- sh -c 'echo $DB_PASSWORD'",
    K + " exec pod -- sh -c 'ls &'",
    K + " exec pod -- sh -c 'ls | tee /tmp/o'",
    K + " exec pod -- sh -c 'psql -c \"select 1\" | tee /tmp/o'",
    K + " exec pod -- sh -c 'ls | grep x /etc/passwd'",
    K + " exec pod -- sh -c 'ls | grep -r x'",
    K + " exec pod -- sh -c 'grep x f'",
    K + " exec pod -- sh -c 'ls <<EOF\nx\nEOF'",
    K + " exec pod -- sh -c '(ls)'",
    K + " exec pod -- sh -c 'amtool silence query; amtool silence add x'",
    K + " exec pod -- sh -c 'ls' extra",
    K + " exec pod -- sh -lc 'ls'",
    K + " exec pod -- bash",
    K + " exec pod -- sh",
    # shape, tools not in the list
    K + " exec pod ls",
    K + " exec pod -- cat /etc/hostname",
    K + " exec pod -- grep x /etc/passwd",
    K + " exec pod -- env",
    K + " exec pod -- printenv",
    K + " exec pod -- sed -i s/a/b/ f",
    K + " exec pod -- ls $X",
    K + " exec pod -- date -s 2020-01-01",
    K + " exec pod -- hostname evil",
    K + " exec pod -- ps e",
    K + " exec pod -- ./amtool silence query",
    K + " exec --as admin pod -- ls",
    K + " exec pod pod2 -- ls",
    "echo pod | xargs " + K + " exec -- ls",
    # review round 1
    K + " exec pod -- bash -c 'ls; (( $(rm -rf /) ))'",
    K + " exec pod -- sh -c 'ls; (( a[$(id)] ))'",
    K + " exec pod -- sh -c 'ls; [[ -f x ]]'",
    K + " exec pod -- sh -c 'ls ${a:-$(id)}'",
    K + " exec pod -- sh -c 'ls $((1+1))'",
    K + " exec pod -- ps -A e",
    K + " exec pod -- ps ax e",
    K + " exec pod -- ps aux e",
    K + " exec pod -- ps -e e",
    K + " exec pod -- ps -o pid,cmd e",
    "for P in 'a -- rm'; do " + K + " exec $P -- ls; done",
    "read P; " + K + " exec $P -- ls",
    "P=$(kubectl get pods -o name | head -1); " + K + " exec ${P#pod/} -- ls",
    "for N in a; do " + K + " -n $N exec p -- ls; done",
    K + " exec p -- psql -c \"select pg_file_write('/x','y',false)\"",
    K + " exec p -- psql -c \"select brin_summarize_new_values('i')\"",
    K + " exec p -- psql -c \"select gin_clean_pending_list('i')\"",
    K + " exec p -- psql -c \"select pg_stat_statements_reset()\"",
    K + " exec p -- psql -c \"select pg_try_advisory_lock(1)\"",
    K + " exec p -- psql -c \"select pg_clear_relation_stats(1)\"",
    K + " exec p -- psql -c \"select pg_restore_relation_stats('a')\"",
    K + " exec p -- psql -c \"select rolpassword from pg_authid\"",
    K + " exec p -- psql -c \"select * from pg_shadow\"",
    K + " exec p -- psql -c \"select * from pg_user_mappings\"",
    K + " exec p -- mysql -e \"select authentication_string from mysql.user\"",
    K + " exec p -- mysql -e \"select * from mysql.user\"",
    K + " exec p -- curl -s http://localhost:5678/webhook/abc",
    K + " exec p -- curl -s http://localhost:5678/webhook-test/abc",
    K + " exec p -- curl -s http://localhost:8080/actuator/env",
    K + " exec p -- curl -s http://localhost:8080/_shutdown",
    K + " exec p -- curl -s http://localhost:6060/debug/pprof/",
    # review round 2
    "P=a; mapfile -t X <<< \"$(echo b)\"; " + K + " exec $X -- ls",
    "readarray -t P <<< \"a -- rm\"; " + K + " exec $P -- ls",
    "printf -v P 'a -- rm'; " + K + " exec $P -- ls",
    "source ./vars.sh; " + K + " exec $P -- ls",
    ". ./vars.sh; " + K + " exec $P -- ls",
    "eval 'P=\"a -- rm\"'; " + K + " exec $P -- ls",
    "declare P='a -- rm'; " + K + " exec $P -- ls",
    "getopts a P; " + K + " exec $P -- ls",
    K + " exec $_ -- ls",
    K + " exec $PWD -- ls",
    K + " exec $OLDPWD -- ls",
    K + " exec $1 -- ls",
    K + " exec $@ -- ls",
    K + " exec $* -- ls",
    K + " -n $_ exec p -- ls",
    K + " exec p -- psql -c \"select sys_exec('id')\"",
    K + " exec p -- psql -c \"select release_lock('x')\"",
    K + " exec p -- mysql -e \"select sleep(5)\"",
    K + " exec p -- psql -c \"select pg_sync_replication_slots()\"",
    K + " exec p -- psql -c \"select my_fn(1)\"",
    K + " exec p -- psql -c \"select public.count(*) from t\"",
    K + " exec p -- psql -c 'select \"count\"(*) from t'",
    K + " exec p -- psql -c \"select count (*) from t where x in (select f(1))\"",
    K + " exec p -- psql -c \"explain analyze select 1\"",
    K + " exec p -- psql -c \"explain (analyze) select 1\"",
    K + " exec p -- mysql -D mysql -e \"show tables\"",
    K + " exec p -- mysql --database=mysql -e \"show tables\"",
    K + " exec p -- mysql mysql -e \"show tables\"",
    K + " exec p -- mysql -e \"select user from mysql.user\"",
    K + " exec p -- mysql -e 'select user from `mysql` . user'",
    K + " exec p -- mysql -e \"select * from mysql.global_priv\"",
    K + " exec p -- mysql -e \"select * from mysql.slave_master_info\"",
    K + " exec p -- psql -c \"select * from pg_subscription\"",
    K + " exec p -- psql -c \"select subconninfo from pg_subscription\"",
    K + " exec p -- psql -c \"select * from information_schema.user_mapping_options\"",
    K + " exec p -- psql -c \"select srvoptions from pg_foreign_server\"",
    # issue #43: SQL quote confusion and credential-catalog gaps
    K + " exec p -- psql -c \"select 1 as \\\"a'\\\", int4pl(1,2), 2 as \\\"'\\\"\"",
    K + " exec p -- mysql -e \"select \\\"a'\\\", sys_exec('id'), \\\"'\\\"\"",
    K + " exec p -- psql -c \"select 1 as \\\"a'\\\", query_to_xml("
    "chr(115)||chr(101)||chr(116)||chr(118)||chr(97)||chr(108)"
    "||chr(40)||chr(39)||chr(115)||chr(39)||chr(44)||chr(49)||chr(41)"
    ", true, true, chr(32)) as q, 2 as \\\"'\\\"\"",
    K + " exec p -- psql -c \"select * from information_schema._pg_user_mappings\"",
    K + " exec p -- sh -c 'mysql -D \"${MYSQL_DATABASE:-mysql}\" -e \"select * from user\"'",
    K + " exec p -- mysql -e 'select * from \"mysql\".user'",
    K + " exec p -- sh -c 'psql -U \"$POSTGRES_PASSWORD\" -c \"select 1\"'",
    K + " exec p -- sh -c 'psql -h \"${DB_SECRET:-x}\" -c \"select 1\"'",
    K + " exec p -- sh -c 'psql -U \"$HOME\" -c \"select 1\"'",
    K + " exec p -- sh -c 'psql -U \"$API_TOKEN\" -c \"select 1\"'",
    # review round 1 (fix round 1)
    ": ${P:='pod -- rm -rf /tmp/x'}; " + K + " exec $P -- ls",
    "true ${P=pod -- rm -rf /tmp/x}; " + K + " exec $P -- ls",
    "echo ${P:='pod -- rm -rf /tmp/x'} >/dev/null; " + K + " -n monitoring exec $P -- " + AM + " silence query",
    "X=${P:=a}; " + K + " exec $P -- ls",
    "cd ${P:=x}; " + K + " exec $P -- ls",
    "function kubectl { command kubectl \"${@/ls/rm}\"; }; " + K + " exec p -- ls -x",
    "kubectl(){ command kubectl \"$@\" -i; }; " + K + " exec p -- ls",
    "shopt -s expand_aliases; alias kubectl='kubectl -i'; " + K + " exec p -- ls",
    "function k { command kubectl \"${@/ls/rm}\"; }; k --context gke_x_prodcluster exec p -- ls -x",
    "k(){ command kubectl \"$@\" -i; }; k --context gke_x_prodcluster exec p -- ls",
    "shopt -s expand_aliases; alias k='kubectl -i'; k --context gke_x_prodcluster exec p -- ls",
    K + " exec p -- bash -c 'ls | grep {pattern,fixture.txt}'",
    K + " exec p -- bash -c 'ls | grep {a..c}'",
    K + " exec p -- sh -c 'ls /tm?'",
    K + " exec p -- sh -c 'ls /tmp/*'",
    K + " exec p -- sh -c 'ls /tmp/[a-z]'",
    K + " exec p -- sh -c 'ls | grep \"x\"{a,b}'",
    K + " exec p -- curl -s 'http://localhost/{a,b}'",
    K + " exec p -- curl -s 'http://localhost/[1-3]'",
    K + " exec p -- curl -s 'http://localhost/x?a=[1-3]'",
    K + " exec p -- ls --unknown",
    K + " exec p -- du --exclude-from=fixture.txt",
    K + " exec p -- du --files0-from=fixture.txt",
    K + " exec p -- ls -Z",
    K + " exec p -- wc --files0-from=f",
    K + " exec p -- df --unknown",
    # PR #78 round 2: SQL tokenizer gaps (issue #43)
    K + " exec p -- psql -c 'select 1 as \"f()\"'",
    K + " exec p -- psql -c 'select 1 #\", int4pl(1,2), 2 #'",
    K + " exec p -- mysql -e \"select 1 #'"
    "\n, release_all_locks(), uuid() #'\"",
    K + " exec p -- mariadb -e \"select 1 #'"
    "\n, release_all_locks(), uuid() #'\"",
    K + " exec p -- mysql -e \"select sys_exec(0x6964)\"",
    K + " exec p -- mysql -e \"select * from mysql #c"
    "\n.user\"",
    K + " exec p -- psql -c \"select rolname, rolpassword from pg_catalog.U&\\\"pg_sh!0061dow\\\" UESCAPE '!'\"",
    K + " exec p -- psql -c \"select * from U&\\\"pg_auth!0069d\\\" UESCAPE '!'\"",
    # PR #78 round 2 regression only: already denied at 15a6e9d; kept for sh -c coverage
    K + " exec p -- sh -c 'psql -c \"select * from U&\\\"pg_auth!0069d\\\" UESCAPE '\\''!'\\''\"'",
    K + " exec p -- sh -c 'mysql -e \"select sys_exec(0x6964)\"'",
    K + " exec p -- sh -c 'mysql -e \"select 1 #x"
    "\nfrom t\"'",
    K + " exec p -- sh -c 'mariadb -e \"select * from mysql #c"
    "\n.user\"'",
    # PR #78 round 3: issue #43 mysql -D default via option-value shift (reproduced on prod)
    K + " exec p -- sh -c 'mariadb -D -h \"${MARIADB_DATABASE:-mysql}\" -e \"select user, password from user\"'",
    K + " exec p -- sh -c 'mysql -D -h \"${MYSQL_DATABASE:-mysql}\" -e \"select * from user\"'",
    K + " exec p -- sh -c 'mysql --user -u \"${MYSQL_DATABASE:-mysql}\" -e \"select * from user\"'",
    K + " exec p -- sh -c 'mysql -D -u \"${MYSQL_DATABASE:-mysql}\" -e \"select * from user\"'",
    K + " exec p -- sh -c 'mysql --database -h \"${MYSQL_DATABASE:-mysql}\" -e \"select * from user\"'",
    K + " exec p -- sh -c 'mysql -h -u \"${MYSQL_DATABASE:-mysql}\" -e \"select * from user\"'",
    K + " exec p -- sh -c 'mysql -u -h \"${MYSQL_DATABASE:-mysql}\" -e \"select * from user\"'",
    K + " exec p -- sh -c 'mysql -D --host \"${MYSQL_DATABASE:-mysql}\" -e \"select * from user\"'",
    K + " exec p -- sh -c 'mysql -D --user \"${MYSQL_DATABASE:-mysql}\" -e \"select * from user\"'",
    K + " exec p -- sh -c 'mariadb -D -u \"${MARIADB_DATABASE:-mysql}\" -e \"select 1\"'",
    K + " exec p -- sh -c 'mariadb --database -h \"${MARIADB_DATABASE:-mysql}\" -e \"select 1\"'",
    # PR #78 round 3: psql meta-commands that leak credentials via RO_SQL_EXTRAS bypass
    K + " exec p -- psql -c '\\deu'",
    K + " exec p -- psql -c '\\deu+'",
    K + " exec p -- psql -c '\\dRs'",
    K + " exec p -- psql -c '\\dRs+'",
    K + " exec p -- psql -c '\\des+'",
    K + " exec p -- psql -c '\\drds'",
    K + " exec p -- sh -c 'psql -c \"\\\\deu+\"'",
    # PR #78 round 5: a long run of doubled `""` in an alias must not stall the cheap deny
    K + " exec p -- psql -c 'select rolname, rolpassword as \"p" + '""' * 7000 + "\" from pg_authid'",
    # PR #78 round 4: shell-variable operators main's CONN_VAR denies (parity with 7b10bc4)
    K + " exec p -- sh -c 'mariadb -D \"${MARIADB_DATABASE:+mysql}\" -e \"select user,password from user\"'",
    K + " exec p -- sh -c 'mariadb -D \"${MARIADB_DATABASE:?mysql}\" -e \"select user,password from user\"'",
    K + " exec p -- sh -c 'mysql -h \"${DB_HOST:0:5}\" -e \"select 1\"'",
    K + " exec p -- sh -c 'mysql -h \"${DB_HOST:-$MYSQL_HOST}\" -e \"select 1\"'",
    K + " exec p -- sh -c 'mysql -D \"${MYSQL_DATABASE=app}\" -e \"select 1\"'",
    K + " exec p -- sh -c 'mysql -h \"${DB_HOST:=-h}\" -e \"select 1\"'",
    K + " exec p -- sh -c 'mysql -u \"${MYSQL_USER:+root}\" -e \"select 1\"'",
    K + " exec p -- sh -c 'psql -U \"${PGUSER:+postgres}\" -c \"select 1\"'",
    K + " exec p -- sh -c 'psql -d \"${POSTGRES_DB=app}\" -c \"select 1\"'",
    K + " exec p -- bash -c 'mariadb -D \"${MARIADB_DATABASE:+mysql}\" -e \"select user,password from user\"'",
    # head-stricter: a default that reads like an option
    K + " exec p -- sh -c 'mysql -h \"${DB_HOST:--e}\" -e \"select 1\"'",
    # review round 2 (fix round 2): whole-line gate
    "shopt -s expand_aliases\nalias other=true kubectl='echo'\n" + K + " exec p -- ls",
    "shopt -s expand_aliases\nalias 'k=echo'\nk --context gke_x_prodcluster exec p -- ls",
    "shopt -s expand_aliases\nalias -- kubectl='kubectl -i'\n" + K + " exec p -- ls",
    "shopt -s expand_aliases\nalias -- k='kubectl -i'\nk --context gke_x_prodcluster exec p -- ls",
    "hash -p /tmp/evil kubectl; " + K + " exec p -- ls",
    "U='http://localhost:9093/api/v2/silence/abc|-XDELETE'; IFS='|'; " + K
    + " -n monitoring exec alertmanager-0 -- curl -s $U",
    "U='http://localhost:9093/api/v2/silences|--post-file=/tmp/s.json'; IFS='|'; " + K
    + " -n monitoring exec alertmanager-0 -- wget -qO- $U",
    "Q='select 1%-o/tmp/x'; IFS=%; " + K + " exec db-0 -- psql -c $Q",
    "P=pod:--:rm:-rf:/data; IFS=:; " + K + " exec $P -- ls",
    "export IFS=:; " + K + " exec p -- ls",
    "P[0]='pod -- id'; " + K + " exec $P -- ls",
    "P[0]='pod -- rm'; " + K + " exec $P -- ls",
    "P+=' -- rm'; " + K + " exec $P -- ls",
    "P=(a b); " + K + " exec $P -- ls",
    "builtin command kubectl --context gke_x_prodcluster exec p -- ls",
    "command kubectl --context gke_x_prodcluster exec p -- ls",
    "set -o posix; " + K + " exec p -- ls",
    "BASH_ENV=/tmp/x " + K + " exec p -- ls",
    "U='http://localhost:9093/x -XDELETE'; " + K + " exec p -- curl -s $U",
    "Q='select 1 -o/tmp/x'; " + K + " exec p -- psql -c $Q",
    "A='alert query'; " + K + " exec p -- amtool $A",
    "P='pod -- rm'; " + K + " exec $P -- ls",
    K + " exec p -- bash -c 'ls # \"\nls | grep {pattern,fixture.txt}'",
    K + " exec p -- sh -c 'ls # comment'",
    # multicall wrappers
    K + " exec p -- ./busybox ls",
    K + " exec p -- /tmp/toybox ls",
    K + " exec p -- busybox busybox ls",
    # ps option allow-list
    K + " exec p -- ps -xyzunknown",
    K + " exec p -- ps -oenviron",
    K + " exec p -- ps -eoenviron",
    # amtool matcher grammar
    K + " exec p -- amtool alert query arbitrary",
    K + " exec p -- amtool silence query abc-123",
    # round 1: allow-list over the parsed outer line. (a) quote-removed spellings
    "export I\\FS=,; " + K + " exec p -- ls",
    "printf -v I''FS ,; " + K + " exec p -- ls",
    "declare I\"\"FS=,; " + K + " exec p -- ls",
    "read -r I''FS <<< ,; " + K + " exec p -- ls",
    "eval I''FS=,; " + K + " exec p -- ls",
    "typeset I''FS=.; " + K + " exec p -- ls",
    "I''FS=,; " + K + " exec p -- ls",
    "sh''opt -s expand_aliases\nal''ias kubectl='kubectl -i'\n" + K + " exec p -- ls",
    ". ./defs.sh; " + K + " exec p -- ls",
    "source ./defs.sh; " + K + " exec p -- ls",
    "eval \"$(cat defs.sh)\"; " + K + " exec p -- ls",
    # (b) splitting and gluing through assignments
    "Q='select'' 1'; " + K + " exec db-0 -- psql -c $Q",
    "V='one two'; " + K + " exec pod -- amtool alert query label=$V",
    "bash -c 'Q=\"select 1\"; " + K + " exec p -- psql -c $Q'",
    "sh -c 'IFS=,; " + K + " exec p -- ls'",
    "P=a*; " + K + " exec $P -- ls",
    "P=$X; " + K + " exec $P -- ls",
    "P=\"a$X\"; " + K + " exec $P -- ls",
    "P=a\\ b; " + K + " exec $P -- ls",
    "P=$(echo a); " + K + " exec $P -- ls",
    "P=`echo a`; " + K + " exec $P -- ls",
    "P=$(" + K + " get pods -o name | head -1); " + K + " exec $P -- ls",
    # (d) one row per gate alternative and allow-list rejection family
    "enable -n kubectl; " + K + " exec p -- ls",
    "PROMPT_COMMAND='kubectl() { :; }'; " + K + " exec p -- ls",
    "ENV=/tmp/x; " + K + " exec p -- ls",
    "BASH_ENV=/tmp/x; " + K + " exec p -- ls",
    "unalias kubectl; " + K + " exec p -- ls",
    "IFS=,; " + K + " exec p -- ls",
    "PATH=/tmp/evil:$PATH; " + K + " exec p -- ls",
    "KUBECONFIG=/tmp/evil; " + K + " exec p -- ls",
    "KUBECTL_EXTERNAL_DIFF=x; " + K + " exec p -- ls",
    "HOME=/tmp/evil; " + K + " exec p -- ls",
    "SHELLOPTS=xtrace; " + K + " exec p -- ls",
    "CDPATH=/tmp; " + K + " exec p -- ls",
    "GLOBIGNORE='*'; " + K + " exec p -- ls",
    "LD_PRELOAD=/tmp/x.so; " + K + " exec p -- ls",
    "export FOO=bar; " + K + " exec p -- ls",
    "export PATH=/tmp/evil:$(echo x); " + K + " exec p -- ls",
    "export PATH=/tmp:$PATH; " + K + " exec p -- ls",
    "export PATH=.:$PATH; " + K + " exec p -- ls",
    "export PATH=:$PATH; " + K + " exec p -- ls",
    "export PATH=$PATH:bin; " + K + " exec p -- ls",
    "export PATH=/opt/homebrew/opt/postgresql/bin:$HOME/bin; " + K + " exec p -- ls",
    "path=/tmp; " + K + " exec p -- ls",
    "fpath=/tmp; " + K + " exec p -- ls",
    "cdpath=/tmp; " + K + " exec p -- ls",
    "module_path=/tmp; " + K + " exec p -- ls",
    "manpath=/tmp; " + K + " exec p -- ls",
    K + " exec p -- wc *",
    K + " exec p -- du -sh *",
    K + " exec p -- ls ~root",
    K + " exec p -- amtool alert query alertname=*",
    K + " exec p -- ls /tm?",
    "V=label=one\r; " + K + " exec p -- amtool alert query $V",
    K + " exec $P${Q} -- ls",
    K + " exec ${!P} -- ls",
    K + " exec ${#P} -- ls",
    K + " exec ${P:1} -- ls",
    K + " exec ${P#pod/} -- ls",
    K + " exec \"$P\" -- ls",
    K + " exec p -- ls ${P}",
    "FOO=1 " + K + " exec p -- ls",
    "declare -x P=a; " + K + " exec $P -- ls",
    "typeset P=a; " + K + " exec $P -- ls",
    "read P; " + K + " exec $P -- ls",
    "printf '%s' x; " + K + " exec p -- ls",
    "eval true; " + K + " exec p -- ls",
    "trap '' EXIT; " + K + " exec p -- ls",
    "alias ll=ls; " + K + " exec p -- ls",
    "shopt -s nullglob; " + K + " exec p -- ls",
    "set -f; " + K + " exec p -- ls",
    "builtin true; " + K + " exec p -- ls",
    "command true; " + K + " exec p -- ls",
    "kubectl() { true; }; " + K + " exec p -- ls",
    "function kubectl { true; }; " + K + " exec p -- ls",
    "(" + K + " exec p -- ls)",
    "{ " + K + " exec p -- ls; }",
    "bash -c '" + K + " exec p -- ls'",
    "if true; then " + K + " exec p -- ls; fi",
    "for i in 1; do " + K + " exec p -- ls; done",
    "true && " + K + " exec p -- ls & ",
    K + " exec p -- ls # comment",
    K + " exec p -- ls > /tmp/out",
    K + " exec p -- ls 2>/tmp/err",
    K + " exec p -- ls | tee /tmp/out",
    K + " exec p -- ls | sh",
    K + " exec p -- ls | xargs echo",
    K + " exec p -- ls |& head",
    K + " exec p -- ls | head -n 1 /etc/passwd",
    K + " exec p -- ls | sed -n 1p",
    "echo $(whoami); " + K + " exec p -- ls",
    "echo `whoami`; " + K + " exec p -- ls",
    "echo $HOME; " + K + " exec p -- ls",
    "echo x > /tmp/f; " + K + " exec p -- ls",
    "sort -u; " + K + " exec p -- ls",
    "head -3 f; " + K + " exec p -- ls",
    "kubectl get pods; " + K + " exec p -- ls",
    "env " + K + " exec p -- ls",
    "P+=x; " + K + " exec $P -- ls",
    "P[1]=x; " + K + " exec $P -- ls",
    "P=(a b); " + K + " exec $P -- ls",
    K + " exec p -- ls {a,b}",
    K + " exec p -- ls $'\\x41'",
    # two execs: one bad one poisons the line
    K + " exec pod -- ls && " + K + " exec pod -- amtool silence add x",
    # issue #72: `?` only on curl/wget URL operands, not on other command words
    K + " exec p -- wc curl http://localhost/a?b",
    K + " exec p -- ls wget http://localhost/a?b",
    # issue #72: one deny row per ASSIGN_DENY name not covered elsewhere
    "PS4=x; " + K + " exec p -- ls",
    "POSIXLY_CORRECT=1; " + K + " exec p -- ls",
    "FUNCNEST=10; " + K + " exec p -- ls",
    "TMPDIR=/tmp; " + K + " exec p -- ls",
    "TIMEFORMAT=x; " + K + " exec p -- ls",
    "SHELL=/bin/sh; " + K + " exec p -- ls",
    "DYLD_INSERT_LIBRARIES=/tmp/x.dylib; " + K + " exec p -- ls",
    # review round 4 (fix round 5): curl/wget `?` in URLs must not bypass binder scan for $P
    "timeout 20 " + K + " exec $P -- curl http://localhost/a?read",
    K + " exec $P -- busybox wget -qO- http://localhost/a?read",
    "timeout 20 " + K + " exec ${P} -- curl http://localhost/a?read",
    # round 6: binder keywords in curl/wget URLs (no `$(`); 4f053cc wrongly allows these
    K + " exec $P -- curl http://localhost/a?mapfile",
    "timeout 20 " + K + " exec ${P} -- busybox wget -qO- http://localhost/a?source",
    "P=$(kubectl get pods -o name | head -1); " + K + " exec $P -- curl http://localhost/a?read",
    # review round 6: head must not be looser than main (prod gke_x_prodcluster)
    "timeout 20 " + K + " exec $P -- busybox wget -qO- http://localhost/a?b | grep '${P:=x}'",
    K + " exec p -- curl http://localhost/a?b | grep \"k()\"",
    K + " exec p -- ps -eo pid,comm",
    K + " exec p -- ps -u peter",
    K + " exec p -- ps -eo pid,args",
    K + " exec p -- ps -o pid= -p1",
    K + " exec p -- ps -fp 1",
  # regression guard only: plain $P/${P} rows above cover binder scan for unresolved pod
    "P=$(kubectl get pods -o name | head -1); " + K + " exec $P -- curl http://localhost/a?mapfile",
    # round 7: head must not allow via sh/bash -c what main denies on direct exec
    K + " exec p -- sh -c 'ps -eo pid,comm'",
    K + " exec p -- sh -c 'ps -u peter'",
    K + " exec p -- sh -c 'ps -o pid= -p1'",
    K + " exec p -- bash -c 'ps -fp 1'",
    K + " exec p -- busybox sh -c 'ps -eo pid,comm'",
    K + " exec p -- busybox sh -c 'ps -u peter'",
    K + " exec p -- sh -c 'ls;ps -eo pid,comm'",
    K + " exec p -- sh -c 'ps -ewwo pid,args'",
    K + " exec p -- sh -c 'ls' | grep \"k()\"",
    K + " exec $P -- sh -c 'ls' | grep '${P:=x}'",
    K + " exec $P -- sh -c 'ls' | grep 'function kubectl'",
    K + " exec p -- sh -c 'ls' | grep 'alias kubectl'",
    # head-only stricter than main (no fail-without on main baseline)
    K + " exec p -- sh -c 'ps -oenviron'",
    K + " exec p -- sh -c 'ls # ; rm -rf /'",
]


class ProdExecReadOnly(HookCase):
    hook = "prod-guard.py"

    def setUp(self):
        super().setUp()
        self.cfg = {"enforce_from": PAST, "exec_enforce_from": PAST, "prod_patterns": ["^gke_x_prodcluster$"]}
        self.write_config({"prod_guard": self.cfg})

    def test_allowed_execs_are_no_finding_and_logged(self):
        for cmd in ALLOW:
            before = len(self.observed())
            self.assertIsNone(self.bash(cmd), cmd)
            new = self.observed()[before:]
            self.assertTrue(new, cmd)
            self.assertEqual({r["kind"] for r in new}, {"exec-allowed"}, cmd)
            self.assertEqual({r["would"] for r in new}, {"log"}, cmd)

    def test_other_execs_stay_a_prod_exec_finding(self):
        for cmd in DENY:
            before = len(self.observed())
            out = self.bash(cmd)
            self.assertIsNotNone(out, cmd)
            self.assertEqual(out["permissionDecision"], "deny", cmd)
            new = self.observed()[before:]
            if any(r["kind"] == "error" and r.get("reason", "").startswith("RareConstruct(") for r in new):
                continue  # #74 option (b): `(( $(…) ))` is a rare construct, denied before any route
            kinds = {r["kind"] for r in new}
            if _remote_is_rare(cmd):
                # #74 option (b): the rare construct sits in the single-quoted remote
                # script, so the outer line parses; exec_leak cannot parse the remote
                # and fails closed, which the secret rule owns.
                self.assertIn("secret", kinds, cmd)
                continue
            # `env` / `printenv` are owned by the secret rule, the rest are prod-exec
            self.assertTrue(kinds & {"prod-exec", "secret"}, cmd)
            if "&&" not in cmd:  # in the two-exec line the first exec is allowed
                self.assertNotIn("exec-allowed", kinds, cmd)
            if "env" not in cmd:
                self.assertIn("prod-exec", kinds, cmd)

    def test_unparseable_outer_line_is_denied(self):
        out = self.bash(K + " exec p -- ls 'unterminated")
        self.assertIsNotNone(out)
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("cannot parse", out.get("permissionDecisionReason", str(out)))

    def test_assign_deny_path_safe_value_blocks_exec_route(self):
        cmd = "PATH=/tmp; " + K + " exec p -- ls"
        out = self.bash(cmd)
        self.assertIsNotNone(out, cmd)
        self.assertEqual(out["permissionDecision"], "deny", cmd)

    def test_assign_deny_globignore_safe_value_blocks_exec_route(self):
        cmd = "GLOBIGNORE=x; " + K + " exec p -- ls"
        out = self.bash(cmd)
        self.assertIsNotNone(out, cmd)
        self.assertEqual(out["permissionDecision"], "deny", cmd)

    def test_assign_deny_prompt_command_safe_value_blocks_exec_route(self):
        cmd = "PROMPT_COMMAND=x; " + K + " exec p -- ls"
        out = self.bash(cmd)
        self.assertIsNotNone(out, cmd)
        self.assertEqual(out["permissionDecision"], "deny", cmd)

    def test_outer_line_ok_called_once_with_many_execs_and_prod_delete(self):
        spec = importlib.util.spec_from_file_location("prodguard_memo", os.path.join(HOOKS, "prod-guard.py"))
        pg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pg)
        calls = []
        real = pg.outer_line_ok

        def counting(text):
            calls.append(text)
            return real(text)

        cmd = "; ".join([K + " exec p -- ls"] * 100) + "; " + K + " delete pod x"
        with mock.patch.object(pg, "outer_line_ok", side_effect=counting):
            pg.evaluate(cmd, self.cfg, cwd=self.dir)
        self.assertEqual(len(calls), 1, "outer_line_ok should run once per line, got %d" % len(calls))

    def test_outer_segments_256k_bare_word_finishes_under_one_second(self):
        spec = importlib.util.spec_from_file_location("prodguard72", os.path.join(HOOKS, "prod-guard.py"))
        pg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pg)
        word = "a" * (256 * 1024)
        t0 = time.time()
        segs = pg.outer_segments(word)
        elapsed = time.time() - t0
        self.assertEqual(len(segs), 1)
        self.assertLess(elapsed, 1.0, "elapsed %.3fs" % elapsed)

    def _timed_deny(self, cmd, limit=1.0):
        t0 = time.time()
        out = self.bash(cmd)
        elapsed = time.time() - t0
        self.assertIsNotNone(out)
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertLess(elapsed, limit, "elapsed %.3fs" % elapsed)

    # PR #78 round 5: 20k doubled `""` before a credential table; main denies these in ~0.2 s
    QQ = '""' * 20000
    SQQ = QQ.replace('"', '\\"')

    def test_20k_doubled_quotes_pg_authid_denied_under_one_second(self):
        self._timed_deny(K + " exec p -- psql -c 'select rolname as \"p" + self.QQ + "\" from pg_authid'")

    def test_20k_doubled_quotes_pg_shadow_denied_under_one_second(self):
        self._timed_deny(K + " exec p -- psql -c 'select usename as \"p" + self.QQ + "\" from pg_shadow'")

    def test_20k_doubled_quotes_mysql_user_denied_under_one_second(self):
        self._timed_deny(K + " exec p -- mariadb -e 'select user as \"p" + self.QQ + "\" from mysql.user'")

    def test_20k_doubled_quotes_pg_authid_sh_c_denied_under_one_second(self):
        self._timed_deny(K + " exec p -- sh -c 'psql -c \"select rolname as \\\"p" + self.SQQ
                         + "\\\" from pg_authid\"'")

    def test_20k_doubled_quotes_pg_shadow_sh_c_denied_under_one_second(self):
        self._timed_deny(K + " exec p -- sh -c 'psql -c \"select usename as \\\"p" + self.SQQ
                         + "\\\" from pg_shadow\"'")

    def test_20k_doubled_quotes_mysql_user_sh_c_denied_under_one_second(self):
        self._timed_deny(K + " exec p -- sh -c 'mariadb -e \"select user as \\\"p" + self.SQQ
                         + "\\\" from mysql.user\"'")

    def test_20k_doubled_quotes_quoted_call_denied_under_one_second(self):
        self._timed_deny(K + " exec p -- psql -c 'select 1 as \"p" + self.QQ + "\", \"f\"(1)'")

    # PR #78 round 6: hard cap on the SQL text the DB route analyses (quadratic call scan)
    A12K = "a" * 12000

    def test_12k_identifier_after_quoted_paren_denied_under_one_second(self):
        self._timed_deny(K + " exec p -- psql -c 'select 1 as \"f(\", " + self.A12K + " from t'")

    def test_12k_identifier_after_quoted_paren_sh_c_denied_under_one_second(self):
        self._timed_deny(K + " exec p -- sh -c 'psql -c \"select 1 as \\\"f(\\\", " + self.A12K
                         + " from t\"'")

    def test_12k_identifier_mysql_and_bash_c_denied_under_one_second(self):
        self._timed_deny(K + " exec p -- mysql -e 'select 1, " + self.A12K + " from t'")
        self._timed_deny(K + " exec p -- bash -c 'mariadb -e \"select 1, " + self.A12K + " from t\"'")

    def test_too_long_sql_reason_is_clear(self):
        out = self.bash(K + " exec p -- psql -c 'select 1 as \"f(\", " + self.A12K + " from t'")
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("SQL text too long to analyse safely", out["permissionDecisionReason"])

    def test_sql_over_total_cap_denied_word_cap_alone_denied(self):
        many = ", ".join("c%d" % i for i in range(800))  # ~5.5k chars, short words
        self._timed_deny(K + " exec p -- psql -c 'select " + many + " from t'")
        self._timed_deny(K + " exec p -- psql -c 'select " + "b" * 1001 + " from t'")

    def test_just_under_cap_read_query_still_allowed(self):
        cols = ", ".join("col_%04d" % i for i in range(380))  # ~3.8k chars, 8-char words
        cmd = K + " exec p -- psql -c 'select " + cols + ", count(*) from t where x in (1, 2)'"
        self.assertLess(len(cmd.split("-c ", 1)[1]), 4000)
        self.assertIsNone(self.bash(cmd))
        self.assertIsNone(self.bash(K + " exec p -- psql -c 'select " + "b" * 1000 + " from t'"))
        # and judged as before: a write or a credential table just under the cap still denies
        self.assertEqual(self.bash(K + " exec p -- psql -c 'select " + cols + " from pg_authid'")
                         ["permissionDecision"], "deny")

    def test_path_export_has_no_redos(self):
        cmd = ("export PATH=/opt/homebrew/opt/postgresql/bin:$HOME/bin; "
               + K + " exec p -- ls")
        t0 = time.time()
        out = self.bash(cmd)
        self.assertLess(time.time() - t0, 2.0)
        self.assertIsNotNone(out)
        self.assertEqual(out["permissionDecision"], "deny")

    def test_secret_rule_wins(self):
        cmd = K + " exec pod -- cat /var/run/secrets/kubernetes.io/serviceaccount/token"
        out = self.bash(cmd)
        self.assertEqual(out["permissionDecision"], "deny")
        kinds = {r["kind"] for r in self.observed()}
        self.assertIn("secret", kinds)
        self.assertNotIn("exec-allowed", kinds)

    def test_observe_mode_logs_what_it_would_deny(self):
        self.write_config({"prod_guard": {k: v for k, v in self.cfg.items() if k != "exec_enforce_from"}})
        self.assertIsNone(self.bash(K + " exec p -- amtool silence add x"))
        self.assertEqual(self.observed()[-1]["kind"], "prod-exec")
        self.assertEqual(self.observed()[-1]["would"], "deny")
        self.assertIsNone(self.bash(K + " exec p -- amtool silence query"))
        self.assertEqual(self.observed()[-1]["kind"], "exec-allowed")

    def test_anchored_exec_still_passes(self):
        day = TODAY.isoformat()
        with open(os.path.join(self.inbox, day + ".md"), "w") as f:
            f.write("- approved: now #restart\n")
        cmd = "PROD_WRITE_OK=inbox/%s.md#restart " % day + K + " exec p -- amtool silence add x"
        self.assertIsNone(self.bash(cmd))
        self.assertIsNotNone(self.bash(K + " exec p -- amtool silence add x"))

    def test_dry_run_and_non_prod_unchanged(self):
        cmd = K + " exec p -- amtool silence add x"
        self.assertIsNone(self.bash(cmd + " --dry-run=client"))
        self.assertIsNone(self.bash("kubectl --context dev-cluster exec p -- amtool silence add x"))


if __name__ == "__main__":
    unittest.main()

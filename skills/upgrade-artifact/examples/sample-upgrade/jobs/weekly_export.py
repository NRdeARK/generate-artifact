import subprocess

subprocess.run(["pg_dump", "--table=status_history", "--file=/tmp/export.sql"], check=True)

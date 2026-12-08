# Single-node dev agent (server + client) with the Firecracker task driver loaded.
plugin_dir = "/opt/nomad/plugins"
plugin "firecracker-task-driver" {}

# Inside the arm64 Lima VM Nomad fingerprints 0 MHz of CPU (no cpufreq data), so every job
# fails placement with 'Dimension "cpu" exhausted'. Declare the capacity: 4 vCPU x 2000.
client {
  cpu_total_compute = 8000
}

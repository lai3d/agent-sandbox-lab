# One Firecracker microVM as a Nomad task. Paths are inside the Lima VM (see 00-setup.sh).
variable "work" { default = "/home/larry.guest/fc" }
variable "kernel" { default = "vmlinux-6.18.62" }
variable "count" { default = 1 }

job "microvm" {
  datacenters = ["dc1"]
  type        = "service"

  group "vm" {
    count = var.count
    restart {
      attempts = 0
      mode     = "fail"
    }
    task "fc" {
      driver = "firecracker-task-driver"
      config {
        Firecracker = "/usr/local/bin/firecracker"
        KernelImage = "${var.work}/${var.kernel}"
        BootDisk    = "${var.work}/nomad-${NOMAD_ALLOC_INDEX}.ext4"
        BootOptions = "keep_bootcon console=ttyS0 reboot=k panic=1"
        Network     = "fcnet"
      }
      # The driver ignores its own Vcpus/Mem options and sizes the VM from this block:
      # vCPUs = cpu / 100, guest memory = memory MB.
      resources {
        cpu    = 200
        memory = 256
      }
    }
  }
}

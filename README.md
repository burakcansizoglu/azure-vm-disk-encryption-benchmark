# Azure Disk Encryption and disk I/O on three Windows VMs

[Read the experiment and results on Nextrazen](https://www.nextrazen.com/blog/azure-vm-disk-encryption-benchmark)

Compare the **Disks → Additional settings → Disks to encrypt** choices in the Azure portal. Azure managed disk server-side encryption stays on across all six disks. Only the guest Azure Disk Encryption (ADE) scope changes.

| VM | ADE scope | Windows C: | NTFS F: |
| --- | --- | --- | --- |
| VM1 | None | BitLocker off | BitLocker off |
| VM2 | OS | BitLocker on | BitLocker off |
| VM3 | All | BitLocker on | BitLocker on |

This is a **disposable, billable lab** for studying existing ADE environments. Microsoft [retires ADE on 15 September 2028](https://learn.microsoft.com/azure/virtual-machines/windows/disk-encryption-overview). Evaluate encryption at host for new deployments. Never point these scripts at existing machines or data. The preparation step formats the one new, empty data disk per VM. No application data is needed.

## Prerequisites

- Bash on Linux or WSL, Python 3.10+ (standard library), Terraform 1.9+ and Azure CLI. Tested with Terraform 1.16.2, Azure CLI 2.94.1 and the locked AzureRM 4.81.0 provider.
- A sandbox subscription with Compute, Network and Key Vault registered and permission to manage a new group, its network, three VMs, disks, snapshots, Key Vault, VM extensions and Run Command. Run Command executes as SYSTEM. Limit who can invoke it.
- Six available regional and Dsv4 vCPUs, three Standard public IPv4 addresses for explicit egress, Windows Server 2022 and ADE support in one zone. The subnet NSG denies new inbound connections. No RDP login is required. Allow access to Azure services and the [DiskSpd 2.3 release](https://github.com/microsoft/diskspd/releases/tag/v2.3).
- Budget for Windows compute, six P10 disks, IPs, four pre-ADE snapshots, Key Vault operations and any networking charges. Run the teardown even after a failure. Protect the local Terraform state and plan, which contain generated Windows passwords. Use a private, non-synced directory.

## Provision

Use a fresh checkout per experiment. Run everything from its root in the same shell. Check the subscription, quota, version and plan before accepting charges. Adjust the image version to one available in your region if the pinned image has aged out. Keep all machines identical.

```bash
set -euo pipefail
umask 077
az login
az account show --query '{name:name,state:state}' -o table
export ARM_SUBSCRIPTION_ID="$(az account show --query id -o tsv)"
export TF_VAR_group="rg-nx-enc-$(python3 -c 'import secrets;print(secrets.token_hex(4))')"
test "$(az group exists -n "$TF_VAR_group")" = false
az vm list-usage -l belgiumcentral -o table
az vm image show -l belgiumcentral \
  --urn MicrosoftWindowsServer:WindowsServer:2022-datacenter-azure-edition:20348.5773.261025 \
  --query name -o tsv
terraform -chdir=infra init
terraform -chdir=infra validate
terraform -chdir=infra plan -out=lab.tfplan
```

Expect a create-only plan. Keep a note of the group name and keep the state available until removal.

```bash
terraform -chdir=infra apply lab.tfplan
python3 scripts/lab.py inventory
```

The Python driver uses Azure CLI against the selected subscription. It checks group and VM tags, geometry, disk names and cache settings. `prepare.ps1` checks Azure instance metadata and the blank disk again, verifies the DiskSpd ZIP SHA-256, creates the NTFS volume and installs the BitLocker feature. The driver restarts the VMs. The following steps are **one-time actions**. Use fresh resources after a partial setup. The snapshots are for the disposable lab only. Production backup and restore testing need separate planning.

```bash
python3 scripts/lab.py prepare
python3 scripts/lab.py snapshot
python3 scripts/lab.py encrypt
```

The last command runs `az vm encryption enable` on VM2 and VM3 using the lab vault, without an extra key encryption key. It leaves VM1 alone. Avoid repeating it while a previous command is pending. Reboots and conversion can take time.

## Check the guests and benchmark

```bash
python3 scripts/lab.py status
python3 scripts/lab.py check
```

Repeat the status and check steps until every volume matches the table. An encrypted volume must be fully encrypted, unlocked and protected. A control volume must be fully decrypted, unlocked and unprotected. Never use an extension success message as the sole readiness check. Only one action Run Command can run per VM. Inspect the Azure Activity Log and VM agent if an invocation fails. Avoid printing recovery passwords, protector details or vault secrets.

```bash
python3 scripts/lab.py measure
python3 scripts/analyze.py "results/$TF_VAR_group" "results/$TF_VAR_group/report"
python3 -B -m unittest discover -s tests -v
```

The three machines run in parallel after the driver checks every guest. Each runs 24 serial jobs against freshly seeded 1 GiB files. Workload order rotates and the first disk changes in round two. Every job uses one thread, unbuffered I/O with write-through, 2 s warm-up and 10 s measurement. Only the script's own test files are deleted. DiskSpd XML is left under `C:\nxbench\run-*` until teardown. A compact per-job summary returns over Run Command. The driver refuses to overwrite results. Archive a partial run and choose a fresh `LAB_RESULTS` directory to repeat the whole batch. Never combine partial runs from different deployments.

| Code | Pattern | Block | Outstanding I/Os | Report |
| --- | --- | --- | ---: | --- |
| rr | random read | 4 KiB | 1 | IOPS |
| rw | random write | 4 KiB | 1 | IOPS |
| sr | sequential read | 1 MiB | 4 | MiB/s |
| sw | sequential write | 1 MiB | 4 | MiB/s |

Open `report/report.html` for the charts and `report/medians.csv` for the ranges and percentage changes. For each profile use VM2 vs VM1 on C: and VM3 vs VM2 on F:. Check VM2 vs VM1 on F: for natural variation. The latency figure is the median of three per-run p99 values. CPU is average whole-VM usage per job. One machine per configuration and short, burst-eligible tests cannot establish the isolated CPU cost, sustained throughput or a universal penalty. The unit tests use temporary synthetic fixtures exclusively.

## Remove the lab

From the same checkout and shell, verify the resource list and save any required results. Only proceed on the disposable group. The driver removes only the pre-ADE snapshots with matching names, source disks and tags. Review Terraform's destroy plan before confirming. Verify the final command returns `false`. A deleted vault is recoverable during its seven-day soft-delete period. Do not purge it.

```bash
az resource list -g "$TF_VAR_group" --query '[].{name:name,type:type}' -o table
python3 scripts/lab.py remove-snapshots
terraform -chdir=infra destroy
az group exists -n "$TF_VAR_group"
```

## References

[Windows ADE scenarios](https://learn.microsoft.com/azure/virtual-machines/windows/disk-encryption-windows) · [Storage encryption options](https://learn.microsoft.com/azure/virtual-machines/disk-encryption-overview) · [Azure Windows Run Command](https://learn.microsoft.com/azure/virtual-machines/windows/run-command) · [DiskSpd options](https://github.com/microsoft/diskspd/wiki/Command-line-and-parameters)

The code here uses the MIT license. DiskSpd is downloaded separately under Microsoft's terms. Raw measurements, credentials, state, screenshots and article art are excluded from this repository.

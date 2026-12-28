terraform {
  required_version = ">= 1.9, < 2"
  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "4.81.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "3.7.2"
    }
  }
}

provider "azurerm" {
  features {
    key_vault {
      purge_soft_delete_on_destroy    = false
      recover_soft_deleted_key_vaults = false
    }
  }
  resource_provider_registrations = "none"
}

variable "group" {
  description = "New lab group. Never reuse or import an existing group."
  type        = string
  validation {
    condition     = can(regex("^rg-nx-enc-[a-z0-9]{4,12}$", var.group))
    error_message = "Use rg-nx-enc- and a fresh suffix of 4-12 lowercase letters or digits."
  }
}
variable "region" {
  type    = string
  default = "belgiumcentral"
}
variable "zone" {
  type    = string
  default = "1"
}
variable "size" {
  type    = string
  default = "Standard_D2s_v4"
}
variable "image_version" {
  type    = string
  default = "20348.5773.261025"
}

locals {
  machines = toset(["VM1", "VM2", "VM3"])
  tags     = { purpose = "nx-bitlocker-benchmark", lifecycle = "disposable" }
}

resource "azurerm_resource_group" "lab" {
  name     = var.group
  location = var.region
  tags     = local.tags
}
resource "azurerm_virtual_network" "lab" {
  name                = "lab-vnet"
  resource_group_name = azurerm_resource_group.lab.name
  location            = azurerm_resource_group.lab.location
  address_space       = ["10.93.0.0/24"]
  tags                = local.tags
}
resource "azurerm_subnet" "lab" {
  name                            = "bench"
  resource_group_name             = azurerm_resource_group.lab.name
  virtual_network_name            = azurerm_virtual_network.lab.name
  address_prefixes                = ["10.93.0.0/26"]
  default_outbound_access_enabled = false
}
resource "azurerm_network_security_group" "lab" {
  name                = "deny-inbound"
  resource_group_name = azurerm_resource_group.lab.name
  location            = azurerm_resource_group.lab.location
  tags                = local.tags
  security_rule {
    name                       = "DenyInbound"
    priority                   = 100
    direction                  = "Inbound"
    access                     = "Deny"
    protocol                   = "*"
    source_port_range          = "*"
    destination_port_range     = "*"
    source_address_prefix      = "*"
    destination_address_prefix = "*"
  }
}
resource "azurerm_subnet_network_security_group_association" "lab" {
  subnet_id                 = azurerm_subnet.lab.id
  network_security_group_id = azurerm_network_security_group.lab.id
}
# Explicit outbound connectivity for Azure Run Command and the DiskSpd download.
resource "azurerm_public_ip" "egress" {
  for_each            = local.machines
  name                = "egress-${each.key}"
  resource_group_name = azurerm_resource_group.lab.name
  location            = azurerm_resource_group.lab.location
  allocation_method   = "Static"
  sku                 = "Standard"
  zones               = [var.zone]
  tags                = local.tags
}
resource "azurerm_network_interface" "nic" {
  for_each                       = local.machines
  name                           = "nic-${each.key}"
  resource_group_name            = azurerm_resource_group.lab.name
  location                       = azurerm_resource_group.lab.location
  accelerated_networking_enabled = true
  tags                           = local.tags
  ip_configuration {
    name                          = "primary"
    subnet_id                     = azurerm_subnet_network_security_group_association.lab.subnet_id
    private_ip_address_allocation = "Dynamic"
    public_ip_address_id          = azurerm_public_ip.egress[each.key].id
  }
}
resource "random_password" "admin" {
  for_each         = local.machines
  length           = 32
  min_lower        = 3
  min_upper        = 3
  min_numeric      = 3
  min_special      = 3
  override_special = "!#%+-_"
}
resource "azurerm_windows_virtual_machine" "vm" {
  for_each                   = local.machines
  name                       = each.key
  resource_group_name        = azurerm_resource_group.lab.name
  location                   = azurerm_resource_group.lab.location
  zone                       = var.zone
  size                       = var.size
  admin_username             = "nxbenchadmin"
  admin_password             = random_password.admin[each.key].result
  network_interface_ids      = [azurerm_network_interface.nic[each.key].id]
  encryption_at_host_enabled = false
  tags                       = local.tags
  os_disk {
    name                 = "os-${each.key}"
    storage_account_type = "Premium_LRS"
    disk_size_gb         = 128
    caching              = "None"
  }
  source_image_reference {
    publisher = "MicrosoftWindowsServer"
    offer     = "WindowsServer"
    sku       = "2022-datacenter-azure-edition"
    version   = var.image_version
  }
}
resource "azurerm_managed_disk" "data" {
  for_each             = local.machines
  name                 = "data-${each.key}"
  resource_group_name  = azurerm_resource_group.lab.name
  location             = azurerm_resource_group.lab.location
  zone                 = var.zone
  storage_account_type = "Premium_LRS"
  create_option        = "Empty"
  disk_size_gb         = 128
  tags                 = local.tags
}
resource "azurerm_virtual_machine_data_disk_attachment" "data" {
  for_each           = local.machines
  managed_disk_id    = azurerm_managed_disk.data[each.key].id
  virtual_machine_id = azurerm_windows_virtual_machine.vm[each.key].id
  lun                = 0
  caching            = "None"
}

data "azurerm_client_config" "current" {}

resource "random_id" "vault" {
  byte_length = 7
}

resource "azurerm_key_vault" "ade" {
  name                        = "nxade${random_id.vault.hex}"
  resource_group_name         = azurerm_resource_group.lab.name
  location                    = azurerm_resource_group.lab.location
  tenant_id                   = data.azurerm_client_config.current.tenant_id
  sku_name                    = "standard"
  enabled_for_disk_encryption = true
  rbac_authorization_enabled  = true
  soft_delete_retention_days  = 7
  tags                        = local.tags
}
output "vault" {
  value = azurerm_key_vault.ade.name
}

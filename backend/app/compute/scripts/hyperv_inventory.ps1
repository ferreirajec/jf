# dcm-hyperv-inventory: what DataCenter Manager reads from a Hyper-V host (read only).
# Runs in Windows PowerShell 5.1 (Windows Server 2016 and later); prints one JSON document.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

function Try-Get([scriptblock]$Block) {
    try { & $Block } catch { $null }
}

function Iso($Value) {
    if ($null -eq $Value) { return $null }
    return ([datetime]$Value).ToUniversalTime().ToString('o')
}

try {
    if (-not (Get-Command Get-VM -ErrorAction SilentlyContinue)) {
        throw 'the Hyper-V PowerShell module is not installed on this host'
    }
    $cs = Get-CimInstance Win32_ComputerSystem
    $bios = Get-CimInstance Win32_BIOS
    $product = Get-CimInstance Win32_ComputerSystemProduct
    $os = Get-CimInstance Win32_OperatingSystem
    $cpus = @(Get-CimInstance Win32_Processor)

    $hostInfo = [ordered]@{
        name         = $env:COMPUTERNAME
        domain       = $cs.Domain
        vendor       = $cs.Manufacturer
        model        = $cs.Model
        serial       = $bios.SerialNumber
        uuid         = $product.UUID
        cpu_model    = ($cpus | Select-Object -First 1).Name
        sockets      = $cpus.Count
        cores        = [int]($cpus | Measure-Object -Property NumberOfCores -Sum).Sum
        threads      = [int]($cpus | Measure-Object -Property NumberOfLogicalProcessors -Sum).Sum
        mhz          = [int]($cpus | Select-Object -First 1).MaxClockSpeed
        memory_bytes = [int64]$cs.TotalPhysicalMemory
        os           = $os.Caption
        os_version   = $os.Version
        boot_time    = Iso $os.LastBootUpTime
    }

    function Ipv4($Alias) {
        @(Try-Get { Get-NetIPAddress -InterfaceAlias $Alias -AddressFamily IPv4 } |
            ForEach-Object { $_.IPAddress } | Where-Object { $_ -and $_ -notlike '169.254.*' })
    }

    $nics = @(Get-NetAdapter -Physical | ForEach-Object {
        # A VLAN set in the NIC driver (a NIC used on its own, e.g. for iSCSI).
        $tag = Try-Get { (Get-NetAdapterAdvancedProperty -Name $_.Name -RegistryKeyword VlanID).RegistryValue }
        [ordered]@{
            name        = $_.Name
            description = $_.InterfaceDescription
            mac         = $_.MacAddress
            speed_bps   = [int64]$_.Speed
            status      = [string]$_.Status
            vlan_id     = $(if ($tag) { [string]($tag | Select-Object -First 1) })
            ips         = @(Ipv4 $_.Name)
        }
    })

    # The host's own adapters on the virtual switches (management, live migration, cluster,
    # storage), with their VLAN and address.
    $hostVnics = @(Try-Get { Get-VMNetworkAdapter -ManagementOS } | ForEach-Object {
        $adapter = $_
        $vlan = Try-Get { Get-VMNetworkAdapterVlan -ManagementOS -VMNetworkAdapterName $adapter.Name }
        [ordered]@{
            name      = $adapter.Name
            switch    = $adapter.SwitchName
            mac       = $adapter.MacAddress
            vlan_mode = $(if ($vlan) { [string]$vlan.OperationMode })
            vlan_id   = $(if ($vlan) { $vlan.AccessVlanId })
            ips       = @(Ipv4 "vEthernet ($($adapter.Name))")
        }
    })

    # iSCSI sessions: from which local address to which target portal.
    $iscsi = @(Try-Get { Get-IscsiConnection } | ForEach-Object {
        [ordered]@{
            initiator = $_.InitiatorAddress
            target    = $_.TargetAddress
            port      = $_.TargetPortNumber
        }
    })

    # LBFO teams: a virtual switch bound to a team uses its member NICs.
    $teams = @(Try-Get { Get-NetLbfoTeam } | ForEach-Object {
        $team = $_
        [ordered]@{
            name        = $team.Name
            description = (Try-Get { (Get-NetAdapter -Name $team.Name).InterfaceDescription })
            members     = @(Get-NetLbfoTeamMember -Team $team.Name | ForEach-Object { $_.InterfaceDescription })
        }
    })

    $switches = @(Get-VMSwitch | ForEach-Object {
        $adapters = @($_.NetAdapterInterfaceDescriptions)
        if (-not $adapters -and $_.NetAdapterInterfaceDescription) { $adapters = @($_.NetAdapterInterfaceDescription) }
        [ordered]@{
            name     = $_.Name
            type     = [string]$_.SwitchType
            adapters = @($adapters | Where-Object { $_ })
        }
    })

    $hbas = @(Try-Get { Get-InitiatorPort } | ForEach-Object {
        [ordered]@{
            type     = [string]$_.ConnectionType
            port     = $_.PortAddress
            node     = $_.NodeAddress
            instance = $_.InstanceName
        }
    })

    $disks = @(Get-Disk | ForEach-Object {
        $disk = $_
        [ordered]@{
            number    = $disk.Number
            unique_id = $disk.UniqueId
            serial    = $disk.SerialNumber
            bus       = [string]$disk.BusType
            model     = $disk.FriendlyName
            size      = [int64]$disk.Size
            paths     = @(Try-Get { Get-Partition -DiskNumber $disk.Number } | ForEach-Object { $_.AccessPaths } | Where-Object { $_ -and $_ -notlike '\\?\*' })
        }
    })

    $volumes = @(Get-Volume | Where-Object { $_.DriveType -eq 'Fixed' -and $_.DriveLetter } | ForEach-Object {
        [ordered]@{
            path  = "$($_.DriveLetter):\"
            label = $_.FileSystemLabel
            fs    = $_.FileSystemType
            size  = [int64]$_.Size
            free  = [int64]$_.SizeRemaining
        }
    })

    # Guest OS name and FQDN from the integration services (KVP exchange).
    $guests = @{}
    Try-Get { Get-CimInstance -Namespace 'root/virtualization/v2' -ClassName Msvm_KvpExchangeComponent } | ForEach-Object {
        $items = @{}
        foreach ($raw in @($_.GuestIntrinsicExchangeItems)) {
            $doc = [xml]$raw
            $name = ($doc.INSTANCE.PROPERTY | Where-Object { $_.NAME -eq 'Name' }).VALUE
            $data = ($doc.INSTANCE.PROPERTY | Where-Object { $_.NAME -eq 'Data' }).VALUE
            if ($name -in @('OSName', 'FullyQualifiedDomainName')) { $items[$name] = $data }
        }
        $guests[[string]$_.SystemName] = $items
    }

    $vms = @(Get-VM | ForEach-Object {
        $vm = $_
        $guest = $guests[[string]$vm.Id]
        [ordered]@{
            name            = $vm.Name
            id              = [string]$vm.Id
            state           = [string]$vm.State
            cpu             = $vm.ProcessorCount
            memory_assigned = [int64]$vm.MemoryAssigned
            memory_startup  = [int64]$vm.MemoryStartup
            dynamic_memory  = [bool]$vm.DynamicMemoryEnabled
            generation      = $vm.Generation
            version         = [string]$vm.Version
            uptime_s        = [int64]$vm.Uptime.TotalSeconds
            integration     = [string]$vm.IntegrationServicesState
            clustered       = [bool]$vm.IsClustered
            path            = $vm.Path
            guest_os        = $(if ($guest) { $guest['OSName'] })
            guest_hostname  = $(if ($guest) { $guest['FullyQualifiedDomainName'] })
            adapters        = @(Get-VMNetworkAdapter -VM $vm | ForEach-Object {
                $vlan = Try-Get { Get-VMNetworkAdapterVlan -VMNetworkAdapter $_ }
                [ordered]@{
                    name      = $_.Name
                    mac       = $_.MacAddress
                    switch    = $_.SwitchName
                    connected = [bool]$_.Connected
                    ips       = @($_.IPAddresses)
                    vlan_mode = $(if ($vlan) { [string]$vlan.OperationMode })
                    vlan_id   = $(if ($vlan) { $vlan.AccessVlanId })
                    vlan_list = $(if ($vlan) { [string]$vlan.AllowedVlanIdListString })
                }
            })
            disks           = @(Get-VMHardDiskDrive -VM $vm | ForEach-Object {
                $vhd = $null
                if ($_.Path) { $vhd = Try-Get { Get-VHD -Path $_.Path } }
                [ordered]@{
                    path       = $_.Path
                    controller = "$($_.ControllerType) $($_.ControllerNumber):$($_.ControllerLocation)"
                    disk       = $_.DiskNumber
                    size       = $(if ($vhd) { [int64]$vhd.Size })
                    file_size  = $(if ($vhd) { [int64]$vhd.FileSize })
                    type       = $(if ($vhd) { [string]$vhd.VhdType })
                }
            })
        }
    })

    $cluster = $null
    if (Get-Command Get-Cluster -ErrorAction SilentlyContinue) {
        $c = Try-Get { Get-Cluster }
        if ($c) {
            $roles = @{}
            Get-ClusterNetwork | ForEach-Object { $roles[[string]$_.Name] = [string]$_.Role }
            $cluster = [ordered]@{
                name   = $c.Name
                domain = $c.Domain
                nodes  = @(Get-ClusterNode | ForEach-Object {
                    $node = $_
                    [ordered]@{
                        name      = $node.Name
                        state     = [string]$node.State
                        addresses = @(Get-ClusterNetworkInterface -Node $node.Name |
                            Where-Object { $roles[[string]$_.Network] -eq 'ClusterAndClient' } |
                            ForEach-Object { $_.Address })
                    }
                })
                csvs   = @(Get-ClusterSharedVolume | ForEach-Object {
                    $info = $_.SharedVolumeInfo | Select-Object -First 1
                    [ordered]@{
                        name  = $_.Name
                        state = [string]$_.State
                        owner = [string]$_.OwnerNode
                        path  = $info.FriendlyVolumeName
                        size  = [int64]$info.Partition.Size
                        free  = [int64]$info.Partition.FreeSpace
                    }
                })
            }
        }
    }

    $result = [ordered]@{
        host     = $hostInfo
        nics     = $nics
        host_vnics = $hostVnics
        iscsi    = $iscsi
        teams    = $teams
        switches = $switches
        hbas     = $hbas
        disks    = $disks
        volumes  = $volumes
        vms      = $vms
        cluster  = $cluster
    }
}
catch {
    $result = [ordered]@{ error = $_.Exception.Message }
}
$result | ConvertTo-Json -Depth 8 -Compress

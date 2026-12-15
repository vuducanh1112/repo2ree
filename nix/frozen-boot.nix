# ----------------------------------------------------------------
# What boots a frozen working environment as a virtual machine.
#
# The root a freeze copied from the author's machine has no kernel and no
# init of its own that ree could trust to start it. These pieces do: a
# kernel, and an initramfs fragment holding an init, a static busybox and
# the modules that reach the virtio network and the 9p share. ree appends
# the frozen root as a second cpio to the fragment, which the kernel
# unpacks over it, and boots the result under QEMU.
#
# The init mounts the workspace over 9p at the host's path, runs the
# command the launcher left there with the machine's own /bin/sh, writes
# its exit code beside it, and powers off.
# ----------------------------------------------------------------
{ pkgs }:

let
  kernel = pkgs.linuxPackages_6_12.kernel;
  imageName = if pkgs.stdenv.hostPlatform.isAarch64 then "Image" else "bzImage";
  kernelImage = pkgs.runCommand "frozen-kernel" { } "cp ${kernel}/${imageName} $out";
  modules = pkgs.makeModulesClosure {
    kernel = kernel.modules;
    firmware = pkgs.runCommand "no-firmware" { } "mkdir -p $out/lib/firmware";
    rootModules = [
      "virtio_pci"
      "virtio_mmio"
      "virtio_net"
      "9pnet_virtio"
      "9p"
    ];
  };
  busybox = pkgs.pkgsStatic.busybox;
  modprobe = "${pkgs.kmod}/bin/modprobe";
  init = pkgs.writeScript "init" ''
    #!${busybox}/bin/sh
    export PATH=${busybox}/bin
    mkdir -p /proc /sys /dev /tmp /run /root /etc
    mount -t proc proc /proc
    mount -t sysfs sys /sys
    mount -t devtmpfs dev /dev
    mkdir -p /dev/pts /dev/shm
    mount -t devpts devpts /dev/pts
    mount -t tmpfs tmpfs /tmp
    mount -t tmpfs tmpfs /dev/shm
    mount -t tmpfs tmpfs /run
    for m in virtio_pci virtio_mmio virtio_net 9pnet_virtio 9p; do
      ${modprobe} -d ${modules} "$m" 2>/dev/null
    done
    ws=$(sed -n 's/.* ws=\([^ ]*\).*/\1/p' /proc/cmdline)
    run=$(sed -n 's/.* run=\([^ ]*\).*/\1/p' /proc/cmdline)
    mkdir -p "$ws"
    i=0
    until mount -t 9p -o trans=virtio,version=9p2000.L,msize=1048576 workspace "$ws" 2>/dev/null; do
      i=$((i + 1))
      if [ "$i" -ge 100 ]; then echo "init: the workspace is not shared" >&2; poweroff -f; fi
      sleep 0.1
    done
    ip link set lo up
    ip link set eth0 up
    ip addr add 10.0.2.15/24 dev eth0
    ip route add default via 10.0.2.2
    echo "nameserver 10.0.2.3" > /etc/resolv.conf
    echo "127.0.0.1 localhost" > /etc/hosts
    grep -q '^root:' /etc/passwd 2>/dev/null || echo "root:x:0:0:root:/root:/bin/sh" >> /etc/passwd
    grep -q '^root:' /etc/group 2>/dev/null || echo "root:x:0:" >> /etc/group
    hostname frozen-working-environment
    if [ -x /bin/sh ]; then
      cd "$ws"
      xargs -0 -x -s 1048576 sh -c 'env -i "$@" /bin/sh "$0/cmd.sh"; echo $? > "$0/exit"' "$run" < "$run/env" > "$run/stdout" 2> "$run/stderr"
    else
      echo "the frozen working environment has no /bin/sh" > "$ws/$run/stderr"
      echo 127 > "$ws/$run/exit"
    fi
    sync
    poweroff -f
  '';
  closure = pkgs.closureInfo {
    rootPaths = [
      init
      modules
    ];
  };
  boot =
    pkgs.runCommand "frozen-boot.cpio"
      {
        nativeBuildInputs = [ pkgs.cpio ];
      }
      ''
        mkdir -p root/nix/store
        while read -r path; do cp -a "$path" root/nix/store/; done < ${closure}/store-paths
        ln -s ${init} root/init
        (cd root && find . | sort | cpio -o -H newc -R 0:0 --reproducible --quiet) > $out
      '';
  qemuSystem = "${pkgs.qemu_kvm}/bin/qemu-system-${pkgs.stdenv.hostPlatform.qemuArch}";
in
{
  bins = {
    qemu-system = qemuSystem;
    frozen-kernel = "${kernelImage}";
    frozen-boot = "${boot}";
  };
  roots = [
    pkgs.qemu_kvm
    kernelImage
    boot
  ];
}

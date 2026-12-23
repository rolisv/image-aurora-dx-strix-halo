# Canonical secret-free Anaconda Kickstart for aurora-dx-strix-halo.
# Rendered into:
#   - output/kickstart/netinst.ks (netinst + bootc install command + optional local overlay)
#   - disk_config/iso.toml (BIB anaconda-iso without bootc install command + %post bootc switch)
#
# Do NOT put real credentials, password hashes, SSH keys, or bootloader --append kargs here.
# Strix Halo kernel arguments are baked into the image via
# system_files/usr/lib/bootc/kargs.d/20-strix-halo.toml.

text --non-interactive

lang en_US.UTF-8
keyboard --vckeymap=us --xlayouts='us'
timezone America/New_York --utc

network --bootproto=dhcp --device=link --activate --onboot=on

# WARNING: Destructive single-disk wipe. Safe for disposable VMs only;
# add a %pre disk-selection guard before using on bare metal.
zerombr
clearpart --all --initlabel --disklabel=gpt
autopart --type=btrfs

rootpw --lock

reboot --eject

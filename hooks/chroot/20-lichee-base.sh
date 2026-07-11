#!/bin/sh
set -eu

guest_groups="adm,dialout,cdrom,audio,dip,video,plugdev,bluetooth,pulse-access,sudo,systemd-journal,netdev,staff"

if ! getent passwd guest >/dev/null; then
    adduser --gecos guest --disabled-login guest
fi
echo "guest:guest" | chpasswd

old_ifs=$IFS
IFS=,
for group in $guest_groups; do
    if ! getent group "$group" >/dev/null; then
        groupadd "$group"
    fi
done
IFS=$old_ifs
usermod -a -G "$guest_groups" guest

if [ -f /etc/sudoers ]; then
    if grep -q '^%sudo[[:space:]]' /etc/sudoers; then
        sed -i 's/^%sudo[[:space:]].*/%sudo ALL=(ALL) NOPASSWD: ALL/' /etc/sudoers
    else
        {
            echo ''
            echo '# Members of the sudo group may gain root privileges'
            echo '%sudo ALL=(ALL) NOPASSWD: ALL'
        } >> /etc/sudoers
    fi
fi

fstab_entry="/dev/mmcblk0p4 / ext4 rw,relatime 0 1"
touch /etc/fstab
if ! grep -Fq "$fstab_entry" /etc/fstab; then
    echo "$fstab_entry" >> /etc/fstab
fi
chmod 0644 /etc/fstab

echo "root:root" | chpasswd

if [ -f /etc/systemd/system.conf ]; then
    if grep -q '^#LogLevel=info' /etc/systemd/system.conf; then
        sed -i 's/^#LogLevel=info/LogLevel=warning/' /etc/systemd/system.conf
    elif grep -q '^LogLevel=' /etc/systemd/system.conf; then
        sed -i 's/^LogLevel=.*/LogLevel=warning/' /etc/systemd/system.conf
    else
        echo 'LogLevel=warning' >> /etc/systemd/system.conf
    fi

    if grep -q '^#LogTarget=journal-or-kmsg' /etc/systemd/system.conf; then
        sed -i 's/^#LogTarget=journal-or-kmsg/LogTarget=journal/' /etc/systemd/system.conf
    elif grep -q '^LogTarget=' /etc/systemd/system.conf; then
        sed -i 's/^LogTarget=.*/LogTarget=journal/' /etc/systemd/system.conf
    else
        echo 'LogTarget=journal' >> /etc/systemd/system.conf
    fi
fi

for unit in \
    NetworkManager-wait-online.service \
    systemd-networkd-wait-online.service \
    wpa_supplicant-wired@.service \
    wpa_supplicant-nl80211@.service \
    wpa_supplicant@.service
do
    systemctl mask "$unit"
done

if [ -f /etc/lightdm/lightdm.conf ]; then
    sed -i 's|^#\?autologin-user=.*|autologin-user=guest|' /etc/lightdm/lightdm.conf
    sed -i 's|^#\?autologin-user-timeout=.*|autologin-user-timeout=0|' /etc/lightdm/lightdm.conf
fi

if [ -f /etc/rc.local ]; then
    chmod 0755 /etc/rc.local
fi

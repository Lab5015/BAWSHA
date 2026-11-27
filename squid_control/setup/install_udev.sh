#!/bin/bash
# Installa la regola udev per l'elettronica Magnicon e aggancia subito il driver.
# Uso:  sudo bash setup/install_udev.sh
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
install -m 0644 "$HERE/99-magnicon.rules" /etc/udev/rules.d/99-magnicon.rules
udevadm control --reload-rules
modprobe ftdi_sio
# aggancio immediato per il dispositivo gia' collegato
echo 0403 c7a1 > /sys/bus/usb-serial/drivers/ftdi_sio/new_id 2>/dev/null || true
sleep 1
udevadm trigger --subsystem-match=tty --action=add
udevadm trigger --subsystem-match=usb-serial --action=add
udevadm settle
ls -l /dev/magnicon /dev/ttyUSB* 2>/dev/null || echo "ATTENZIONE: nessuna porta ttyUSB creata"
for d in /sys/bus/usb-serial/devices/ttyUSB*; do
    [ -e "$d/latency_timer" ] && echo "$(basename "$d") latency_timer = $(cat "$d/latency_timer") ms"
done

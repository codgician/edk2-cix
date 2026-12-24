# PID 1 in the test initrd: after ExitBootServices, compare the TPM with the
# TCG2 event log the firmware left. Prints one FTPM-QEMU verdict, then powers off.
mkdir -p /proc /sys /dev /tmp /data/tee
mount -t proc proc /proc && mount -t sysfs sysfs /sys && mount -t devtmpfs dev /dev
mount -t securityfs securityfs /sys/kernel/security
fail() { dmesg | grep -i -E "tpm|tee|efi:"; echo "FTPM-QEMU: FAIL $*"; poweroff -f; }
fv=$(sed -n 's/.*ftpm\.fv=\([0-9a-f]*\).*/\1/p' /proc/cmdline)
hashes=$(sed -n 's/.*ftpm\.hashes=\([0-9a-z,]*\).*/\1/p' /proc/cmdline)

modprobe -d $MODROOT optee && modprobe -d $MODROOT tpm_ftpm_tee || fail "modprobe"
tee-supplicant -d --fs-parent-path /data/tee
i=0; while [ ! -e /dev/tpm0 ] && [ $i -lt 30 ]; do sleep 1; i=$((i + 1)); done
if grep -q ftpm.ta=false /proc/cmdline; then
  [ -e /dev/tpm0 ] && fail "a TPM without its TA"
  echo "FTPM-QEMU: PASS TPM absent"; poweroff -f
fi
[ -e /dev/tpm0 ] || fail "no /dev/tpm0"
export TPM2TOOLS_TCTI=device:/dev/tpmrm0

cat /sys/kernel/security/tpm0/binary_bios_measurements > /tmp/log.bin
[ -s /tmp/log.bin ] || fail "no event log"
tpm2_eventlog /tmp/log.bin > /tmp/log.yaml || fail "tpm2_eventlog"
# "bank pcr value" lines from the "pcrs:" section of tpm2_eventlog and from tpm2_pcrread.
norm() { awk '/^ *[a-z0-9]+:$/ {b=$1; sub(":","",b)} /^ *[0-9]+ *: 0x/ && $1 < 8 {print b, $1, tolower($3)}'; }
sed -n '/^pcrs:/,$p' /tmp/log.yaml | norm | sort > /tmp/replay
banks=$(tpm2_getcap pcrs | awk '/^ *- [a-z0-9]+: \[ *0/ {sub(":","",$2); print $2}' | paste -sd, -)
[ -n "$banks" ] && [ "$banks" = "$hashes" ] || fail "TPM banks '$banks', firmware hashes '$hashes'"
tpm2_pcrread "$(echo $banks | sed 's/,/:0,1,2,3,4,5,6,7+/g; s/$/:0,1,2,3,4,5,6,7/')" | norm | sort > /tmp/tpm
echo "active banks: $banks"; cat /tmp/tpm
[ $(wc -l < /tmp/tpm) -eq $((8 * $(echo $banks | tr , ' ' | wc -w))) ] || fail "PCR read"
diff /tmp/replay /tmp/tpm || fail "PCRs 0-7 differ from the event log replay"
awk '/PCRIndex:/ {p = $2 == 0; f = 0} p && /EV_EFI_PLATFORM_FIRMWARE_BLOB2/ {f = 1} f && /Digest:/' /tmp/log.yaml > /tmp/pcr0
grep -qi "$fv" /tmp/pcr0 || { sed -n "/PCRIndex: 0$/,+12p" /tmp/log.yaml; fail "PCR0 lacks the FVMAIN measurement $fv"; }
echo "FTPM-QEMU: PASS banks=$banks"
poweroff -f

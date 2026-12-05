#!/usr/bin/env bash
# Fail when an image written by FlashUpdate would reach the OP-TEE secure
# storage on the SPI NOR.
#
#   check-flash-layout.sh IMAGE HEADER_OFFSET TZCONFIG TZCONFIG_OFFSET
#
# IMAGE holds a CIX firmware header (0x55AA55AA) at HEADER_OFFSET: 0 for
# cix_flash_ota.bin, 0x100000 for cix_flash_all.bin. TZCONFIG holds the
# trustzone_config table at TZCONFIG_OFFSET.
#
# The OP-TEE core shipped up to CIX 2026Q2 RC4 (and in Radxa 1.3.x) gives its
# NOR file system a fixed 2 MiB at secure_storage_addr, whatever
# secure_storage_size says: the partition header and FAT sit at its start and
# file data is allocated from its top. Every byte of that window is therefore
# OP-TEE's.
set -euo pipefail

image=$1
header=$(($2))
tzconfig=$3
tzoffset=$(($4))

u8() { od -An -tu1 -j "$(($2))" -N1 "$1" | tr -d ' '; }
u32() { od -An -tu4 -j "$(($2))" -N4 "$1" | tr -d ' '; }
hex() { printf '0x%x' "$1"; }

if [[ $(u32 "$image" "$header") -ne $((0x55aa55aa)) ]]; then
	echo "$image: no firmware header at $(hex "$header")" >&2
	exit 1
fi
if [[ $(u32 "$tzconfig" "$tzoffset + 12") -ne $((0x46435a54)) ]]; then
	echo "$tzconfig: no TZCF table at $(hex "$tzoffset")" >&2
	exit 1
fi

if [[ $(u8 "$tzconfig" "$tzoffset + 27") -ne 1 ]]; then
	echo "Secure NOR storage disabled; no layout constraint."
	exit 0
fi
secure_base=$(u32 "$tzconfig" "$tzoffset + 28")
secure_size=$(u32 "$tzconfig" "$tzoffset + 32")
((secure_size < 0x200000)) && secure_size=$((0x200000))
secure_end=$((secure_base + secure_size))

status=0
count=$(u32 "$image" "$header + 8")
for ((i = 0; i < count; i++)); do
	entry=$((header + 16 + 16 * i))
	type=$(u32 "$image" "$entry")
	base=$(u32 "$image" "$entry + 4")
	length=$(u32 "$image" "$entry + 8")
	# Flash writes erase whole 4 KiB sectors.
	end=$(((base + length + 0xfff) & ~0xfff))
	if ((base < secure_end && end > secure_base)); then
		echo "Image type $type at $(hex "$base")..$(hex "$end") overlaps secure storage $(hex "$secure_base")..$(hex "$secure_end")" >&2
		status=1
	fi
done
exit "$status"

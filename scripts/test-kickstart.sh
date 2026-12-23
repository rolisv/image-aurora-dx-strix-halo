#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

TEST_DIR="${TEST_DIR:-${REPO_ROOT}/output/test}"
FEDORA_RELEASE="${FEDORA_RELEASE:-45}"
FEDORA_ISO_NAME="${FEDORA_ISO_NAME:-Fedora-Everything-netinst-x86_64-45-1.4.iso}"
FEDORA_CHECKSUM_NAME="${FEDORA_CHECKSUM_NAME:-Fedora-Everything-45-1.4-x86_64-CHECKSUM}"
FEDORA_ISO_BASE_URL="${FEDORA_ISO_BASE_URL:-https://download.fedoraproject.org/pub/fedora/linux/releases/${FEDORA_RELEASE}/Everything/x86_64/iso}"

NETINST_KS="${NETINST_KS:-${REPO_ROOT}/output/kickstart/netinst.ks}"
KS_OVERLAY="${KS_OVERLAY:-}"
OUTPUT_ISO="${OUTPUT_ISO:-${TEST_DIR}/aurora-ks-test.iso}"
DISK_IMAGE="${DISK_IMAGE:-${TEST_DIR}/aurora-test-disk.qcow2}"
DISK_SIZE="${DISK_SIZE:-64G}"

OVMF_CODE="${OVMF_CODE:-/usr/share/edk2/x64/OVMF_CODE.4m.fd}"
OVMF_VARS_SRC="${OVMF_VARS_SRC:-/usr/share/edk2/x64/OVMF_VARS.4m.fd}"
OVMF_VARS_COPY="${OVMF_VARS_COPY:-${TEST_DIR}/OVMF_VARS.fd}"

SERIAL_LOG="${SERIAL_LOG:-${TEST_DIR}/serial.log}"
TIMEOUT_SECONDS="${TIMEOUT_SECONDS:-1800}"
QEMU_SMP="${QEMU_SMP:-4}"
QEMU_MEM="${QEMU_MEM:-8G}"

MKKSISO_IMAGE="${MKKSISO_IMAGE:-localhost/fedora-mkksiso:46-rootless}"
MKKSISO_BASE_IMAGE="${MKKSISO_BASE_IMAGE:-quay.io/fedora/fedora-minimal:46}"
KS_CMDLINE="${KS_CMDLINE:-console=ttyS0,115200n8 inst.text}"

MODE="full"

usage() {
	cat <<EOF
Usage: $(basename "$0") [OPTIONS]

Run a headless QEMU unattended install test against a stock Fedora ${FEDORA_RELEASE}
Everything netinst ISO with the rendered netinst Kickstart injected via mkksiso.

Options:
  --overlay PATH    Append an untracked local Kickstart overlay to netinst.ks only
  --verify-only     Only download/cache and checksum-verify the Fedora netinst ISO
  --build-iso-only  Render/validate Kickstart, verify ISO, and build test ISO via mkksiso
  -h, --help        Show this help message

Environment overrides:
  TEST_DIR, FEDORA_RELEASE, FEDORA_ISO_NAME, FEDORA_CHECKSUM_NAME,
  FEDORA_ISO_BASE_URL, KS_OVERLAY, OUTPUT_ISO, DISK_IMAGE, DISK_SIZE,
  OVMF_CODE, OVMF_VARS_SRC, SERIAL_LOG, TIMEOUT_SECONDS, QEMU_SMP, QEMU_MEM,
  MKKSISO_IMAGE, MKKSISO_BASE_IMAGE, KS_CMDLINE
EOF
}

while [[ $# -gt 0 ]]; do
	case "$1" in
	--overlay)
		[[ $# -ge 2 ]] || {
			echo "ERROR: --overlay requires a path" >&2
			exit 2
		}
		KS_OVERLAY="$2"
		shift 2
		;;
	--verify-only)
		MODE="verify"
		shift
		;;
	--build-iso-only)
		MODE="iso"
		shift
		;;
	-h | --help)
		usage
		exit 0
		;;
	*)
		echo "ERROR: unknown option: $1" >&2
		usage >&2
		exit 2
		;;
	esac
done

require_cmd() {
	if ! command -v "$1" >/dev/null 2>&1; then
		echo "ERROR: required command not found: $1" >&2
		exit 1
	fi
}

download_file() {
	local url="$1"
	local dest="$2"
	local tmp="${dest}.tmp.$$"
	echo "Downloading ${url} -> ${dest}"
	if ! curl -fL --retry 3 --retry-delay 5 -o "${tmp}" "${url}"; then
		rm -f "${tmp}"
		echo "ERROR: failed to download ${url}" >&2
		exit 1
	fi
	mv -f "${tmp}" "${dest}"
}

verify_iso_checksum() {
	local iso_path="$1"
	local checksum_path="$2"
	local iso_name
	iso_name="$(basename "${iso_path}")"

	local checksum_line
	checksum_line="$(grep -F "SHA256 (${iso_name}) = " "${checksum_path}" || true)"
	if [[ -z "${checksum_line}" ]]; then
		echo "ERROR: no SHA256 entry for ${iso_name} found in ${checksum_path}" >&2
		exit 1
	fi

	echo "Verifying SHA256 checksum for ${iso_name}..."
	if ! (cd "$(dirname "${iso_path}")" && printf '%s\n' "${checksum_line}" | sha256sum -c -); then
		echo "ERROR: checksum verification FAILED for ${iso_path}; aborting before mkksiso/QEMU." >&2
		exit 1
	fi
}

ensure_fedora_iso() {
	require_cmd curl
	require_cmd sha256sum

	mkdir -p "${TEST_DIR}"
	local iso_path="${TEST_DIR}/${FEDORA_ISO_NAME}"
	local checksum_path="${TEST_DIR}/${FEDORA_CHECKSUM_NAME}"

	if [[ ! -f "${checksum_path}" ]]; then
		download_file "${FEDORA_ISO_BASE_URL}/${FEDORA_CHECKSUM_NAME}" "${checksum_path}"
	fi
	if [[ ! -f "${iso_path}" ]]; then
		download_file "${FEDORA_ISO_BASE_URL}/${FEDORA_ISO_NAME}" "${iso_path}"
	fi

	verify_iso_checksum "${iso_path}" "${checksum_path}"
}

render_and_validate_ks() {
	require_cmd python3
	require_cmd ksvalidator

	python3 "${REPO_ROOT}/scripts/render-kickstart.py" --check

	local render_args=(
		--netinst-out "${NETINST_KS}"
	)
	if [[ -n "${KS_OVERLAY}" ]]; then
		if [[ ! -f "${KS_OVERLAY}" ]]; then
			echo "ERROR: overlay file not found: ${KS_OVERLAY}" >&2
			exit 1
		fi
		render_args+=(--overlay "${KS_OVERLAY}")
	fi

	python3 "${REPO_ROOT}/scripts/render-kickstart.py" "${render_args[@]}"
	ksvalidator -v "F${FEDORA_RELEASE}" "${NETINST_KS}"
}

ensure_mkksiso_image() {
	if podman image exists "${MKKSISO_IMAGE}"; then
		echo "Reusing cached Podman image ${MKKSISO_IMAGE}"
		return 0
	fi

	echo "Building rootless Podman mkksiso tool image ${MKKSISO_IMAGE} from ${MKKSISO_BASE_IMAGE}..."
	local tmp_dir
	tmp_dir="$(mktemp -d)"
	cat >"${tmp_dir}/Containerfile" <<EOF
FROM ${MKKSISO_BASE_IMAGE}
RUN dnf -y install lorax-mkksiso && dnf clean all
EOF
	podman build --tag "${MKKSISO_IMAGE}" "${tmp_dir}"
	rm -rf "${tmp_dir}"
}

build_test_iso() {
	local iso_path="${TEST_DIR}/${FEDORA_ISO_NAME}"
	local out_dir
	out_dir="$(dirname "${OUTPUT_ISO}")"
	local out_name
	out_name="$(basename "${OUTPUT_ISO}")"
	mkdir -p "${out_dir}"
	rm -f "${OUTPUT_ISO}"

	if command -v mkksiso >/dev/null 2>&1; then
		echo "Running host mkksiso to build ${OUTPUT_ISO}..."
		mkksiso \
			--ks "${NETINST_KS}" \
			--cmdline "${KS_CMDLINE}" \
			"${iso_path}" \
			"${OUTPUT_ISO}"
	else
		require_cmd podman
		ensure_mkksiso_image
		echo "Running containerized mkksiso (${MKKSISO_IMAGE}) to build ${OUTPUT_ISO}..."
		podman run --rm \
			--security-opt label=disable \
			-v "$(dirname "${iso_path}"):/in:ro" \
			-v "${out_dir}:/out" \
			-v "${NETINST_KS}:/ks/netinst.ks:ro" \
			"${MKKSISO_IMAGE}" \
			mkksiso \
			--ks /ks/netinst.ks \
			--cmdline "${KS_CMDLINE}" \
			"/in/$(basename "${iso_path}")" \
			"/out/${out_name}"
	fi

	if [[ ! -s "${OUTPUT_ISO}" ]]; then
		echo "ERROR: expected test ISO was not created: ${OUTPUT_ISO}" >&2
		exit 1
	fi
	echo "Built test ISO: ${OUTPUT_ISO}"
}

print_serial_tail() {
	if [[ -f "${SERIAL_LOG}" ]]; then
		echo "----- Last 100 lines of ${SERIAL_LOG} -----" >&2
		tail -n 100 "${SERIAL_LOG}" >&2 || true
		echo "----- End serial log tail -----" >&2
	fi
}

check_serial_errors() {
	local pattern
	pattern='Traceback \(most recent call last\):|An unknown error has occurred|KickstartError|The following problem occurred on line|Fatal error|Pane is dead|Entering emergency mode|dracut-initqueue.*Could not boot'
	if [[ -f "${SERIAL_LOG}" ]] && grep -E -q "${pattern}" "${SERIAL_LOG}"; then
		echo "ERROR: fatal installer error or traceback detected in ${SERIAL_LOG}" >&2
		grep -E -n -C 2 "${pattern}" "${SERIAL_LOG}" | head -n 40 >&2 || true
		print_serial_tail
		return 1
	fi
	return 0
}

run_qemu() {
	require_cmd qemu-system-x86_64
	require_cmd qemu-img
	require_cmd timeout

	if [[ ! -r "${OVMF_CODE}" ]]; then
		echo "ERROR: OVMF code firmware not readable: ${OVMF_CODE}" >&2
		exit 1
	fi
	if [[ ! -r "${OVMF_VARS_SRC}" ]]; then
		echo "ERROR: OVMF vars firmware not readable: ${OVMF_VARS_SRC}" >&2
		exit 1
	fi

	mkdir -p "${TEST_DIR}"
	rm -f "${DISK_IMAGE}"
	echo "Creating fresh sparse ${DISK_SIZE} qcow2 disk at ${DISK_IMAGE}"
	qemu-img create -f qcow2 "${DISK_IMAGE}" "${DISK_SIZE}"
	cp -f "${OVMF_VARS_SRC}" "${OVMF_VARS_COPY}"
	: >"${SERIAL_LOG}"

	echo "Starting headless QEMU (timeout=${TIMEOUT_SECONDS}s, smp=${QEMU_SMP}, mem=${QEMU_MEM})..."
	echo "Serial console log: ${SERIAL_LOG}"

	local rc=0
	set +e
	timeout --foreground -k 30 "${TIMEOUT_SECONDS}" \
		qemu-system-x86_64 \
		-machine q35,accel=kvm \
		-cpu host \
		-smp "${QEMU_SMP}" \
		-m "${QEMU_MEM}" \
		-drive "if=pflash,format=raw,readonly=on,file=${OVMF_CODE}" \
		-drive "if=pflash,format=raw,file=${OVMF_VARS_COPY}" \
		-drive "if=virtio,format=qcow2,file=${DISK_IMAGE}" \
		-cdrom "${OUTPUT_ISO}" \
		-boot d \
		-nic user,model=virtio-net-pci \
		-display none \
		-serial "file:${SERIAL_LOG}" \
		-no-reboot
	rc=$?
	set -e

	if [[ "${rc}" -eq 124 || "${rc}" -eq 137 ]]; then
		echo "ERROR: QEMU install timed out after ${TIMEOUT_SECONDS}s" >&2
		print_serial_tail
		exit 1
	elif [[ "${rc}" -ne 0 ]]; then
		echo "ERROR: QEMU exited non-zero (rc=${rc})" >&2
		print_serial_tail
		exit "${rc}"
	fi

	check_serial_errors

	if [[ ! -s "${DISK_IMAGE}" ]]; then
		echo "ERROR: scratch disk missing or empty after install: ${DISK_IMAGE}" >&2
		print_serial_tail
		exit 1
	fi

	echo "SUCCESS: unattended Kickstart install completed cleanly."
	echo "Installed scratch disk: ${DISK_IMAGE}"
	echo "Serial log: ${SERIAL_LOG}"
}

main() {
	ensure_fedora_iso
	if [[ "${MODE}" == "verify" ]]; then
		exit 0
	fi

	render_and_validate_ks
	build_test_iso
	if [[ "${MODE}" == "iso" ]]; then
		exit 0
	fi

	run_qemu
}

main

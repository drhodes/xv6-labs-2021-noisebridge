
# To compile and run with a lab solution, set the lab name in lab.mk
# (e.g., LAB=util).  Run make grade to test solution with the lab's
# grade script (e.g., grade-lab-util).

-include conf/lab.mk

K=kernel
U=user

OBJS = \
  $K/entry.o \
  $K/kalloc.o \
  $K/string.o \
  $K/main.o \
  $K/vm.o \
  $K/proc.o \
  $K/swtch.o \
  $K/trampoline.o \
  $K/trap.o \
  $K/syscall.o \
  $K/sysproc.o \
  $K/bio.o \
  $K/fs.o \
  $K/log.o \
  $K/sleeplock.o \
  $K/file.o \
  $K/pipe.o \
  $K/exec.o \
  $K/sysfile.o \
  $K/kernelvec.o \
  $K/plic.o \
  $K/virtio_disk.o

OBJS_KCSAN = \
  $K/start.o \
  $K/console.o \
  $K/printf.o \
  $K/uart.o \
  $K/spinlock.o

ifdef KCSAN
OBJS_KCSAN += \
	$K/kcsan.o
endif

ifeq ($(LAB),pgtbl)
OBJS += \
	$K/vmcopyin.o
endif

ifeq ($(LAB),$(filter $(LAB), pgtbl lock))
OBJS += \
	$K/stats.o\
	$K/sprintf.o
endif


ifeq ($(LAB),net)
OBJS += \
	$K/e1000.o \
	$K/net.o \
	$K/sysnet.o \
	$K/pci.o
endif


# riscv64-unknown-elf- or riscv64-linux-gnu-
# perhaps in /opt/riscv/bin
#TOOLPREFIX = 

# Try to infer the correct TOOLPREFIX if not set
ifndef TOOLPREFIX
TOOLPREFIX := $(shell if riscv64-unknown-elf-objdump -i 2>&1 | grep 'elf64-big' >/dev/null 2>&1; \
	then echo 'riscv64-unknown-elf-'; \
	elif riscv64-linux-gnu-objdump -i 2>&1 | grep 'elf64-big' >/dev/null 2>&1; \
	then echo 'riscv64-linux-gnu-'; \
	elif riscv64-unknown-linux-gnu-objdump -i 2>&1 | grep 'elf64-big' >/dev/null 2>&1; \
	then echo 'riscv64-unknown-linux-gnu-'; \
	else echo "***" 1>&2; \
	echo "*** Error: Couldn't find a riscv64 version of GCC/binutils." 1>&2; \
	echo "*** To turn off this error, run 'gmake TOOLPREFIX= ...'." 1>&2; \
	echo "***" 1>&2; exit 1; fi)
endif

QEMU = qemu-system-riscv64

CC = $(TOOLPREFIX)gcc
AS = $(TOOLPREFIX)gas
LD = $(TOOLPREFIX)ld
OBJCOPY = $(TOOLPREFIX)objcopy
OBJDUMP = $(TOOLPREFIX)objdump

CFLAGS = -Wall -Werror -O -fno-omit-frame-pointer -ggdb

ifdef LAB
LABUPPER = $(shell echo $(LAB) | tr a-z A-Z)
XCFLAGS += -DSOL_$(LABUPPER) -DLAB_$(LABUPPER)
endif

CFLAGS += $(XCFLAGS)
CFLAGS += -MD
CFLAGS += -mcmodel=medany
CFLAGS += -ffreestanding -fno-common -nostdlib -mno-relax
CFLAGS += -I.
CFLAGS += $(shell $(CC) -fno-stack-protector -E -x c /dev/null >/dev/null 2>&1 && echo -fno-stack-protector)

ifeq ($(LAB),net)
CFLAGS += -DNET_TESTS_PORT=$(SERVERPORT)
endif

ifdef KCSAN
CFLAGS += -DKCSAN
KCSANFLAG = -fsanitize=thread
endif

# Disable PIE when possible (for Ubuntu 16.10 toolchain)
ifneq ($(shell $(CC) -dumpspecs 2>/dev/null | grep -e '[^f]no-pie'),)
CFLAGS += -fno-pie -no-pie
endif
ifneq ($(shell $(CC) -dumpspecs 2>/dev/null | grep -e '[^f]nopie'),)
CFLAGS += -fno-pie -nopie
endif

LDFLAGS = -z max-page-size=4096

$K/kernel: $(OBJS) $(OBJS_KCSAN) $K/kernel.ld $U/initcode
	$(LD) $(LDFLAGS) -T $K/kernel.ld -o $K/kernel $(OBJS) $(OBJS_KCSAN)
	$(OBJDUMP) -S $K/kernel > $K/kernel.asm
	$(OBJDUMP) -t $K/kernel | sed '1,/SYMBOL TABLE/d; s/ .* / /; /^$$/d' > $K/kernel.sym

$(OBJS): EXTRAFLAG := $(KCSANFLAG)

$K/%.o: $K/%.c
	$(CC) $(CFLAGS) $(EXTRAFLAG) -c -o $@ $<


$U/initcode: $U/initcode.S
	$(CC) $(CFLAGS) -march=rv64g -nostdinc -I. -Ikernel -c $U/initcode.S -o $U/initcode.o
	$(LD) $(LDFLAGS) -N -e start -Ttext 0 -o $U/initcode.out $U/initcode.o
	$(OBJCOPY) -S -O binary $U/initcode.out $U/initcode
	$(OBJDUMP) -S $U/initcode.o > $U/initcode.asm

tags: $(OBJS) _init
	etags *.S *.c

ULIB = $U/ulib.o $U/usys.o $U/printf.o $U/umalloc.o

ifeq ($(LAB),$(filter $(LAB), pgtbl lock))
ULIB += $U/statistics.o
endif

_%: %.o $(ULIB)
	$(LD) $(LDFLAGS) -N -e main -Ttext 0 -o $@ $^
	$(OBJDUMP) -S $@ > $*.asm
	$(OBJDUMP) -t $@ | sed '1,/SYMBOL TABLE/d; s/ .* / /; /^$$/d' > $*.sym

$U/usys.S : $U/usys.pl
	perl $U/usys.pl > $U/usys.S

$U/usys.o : $U/usys.S
	$(CC) $(CFLAGS) -c -o $U/usys.o $U/usys.S

$U/_forktest: $U/forktest.o $(ULIB)
	# forktest has less library code linked in - needs to be small
	# in order to be able to max out the proc table.
	$(LD) $(LDFLAGS) -N -e main -Ttext 0 -o $U/_forktest $U/forktest.o $U/ulib.o $U/usys.o
	$(OBJDUMP) -S $U/_forktest > $U/forktest.asm

mkfs/mkfs: mkfs/mkfs.c $K/fs.h $K/param.h
	gcc $(XCFLAGS) -Werror -Wall -Wno-stringop-truncation -I. -o mkfs/mkfs mkfs/mkfs.c

# Prevent deletion of intermediate files, e.g. cat.o, after first build, so
# that disk image changes after first build are persistent until clean.  More
# details:
# http://www.gnu.org/software/make/manual/html_node/Chained-Rules.html
.PRECIOUS: %.o

UPROGS=\
	$U/_cat\
	$U/_echo\
	$U/_forktest\
	$U/_grep\
	$U/_init\
	$U/_kill\
	$U/_ln\
	$U/_ls\
	$U/_mkdir\
	$U/_rm\
	$U/_sh\
	$U/_stressfs\
	$U/_usertests\
	$U/_grind\
	$U/_wc\
	$U/_zombie\




ifeq ($(LAB),$(filter $(LAB), pgtbl lock))
UPROGS += \
	$U/_stats
endif

ifeq ($(LAB),traps)
UPROGS += \
	$U/_call\
	$U/_bttest
endif

ifeq ($(LAB),lazy)
UPROGS += \
	$U/_lazytests
endif

ifeq ($(LAB),cow)
UPROGS += \
	$U/_cowtest
endif

ifeq ($(LAB),thread)
UPROGS += \
	$U/_uthread

$U/uthread_switch.o : $U/uthread_switch.S
	$(CC) $(CFLAGS) -c -o $U/uthread_switch.o $U/uthread_switch.S

$U/_uthread: $U/uthread.o $U/uthread_switch.o $(ULIB)
	$(LD) $(LDFLAGS) -N -e main -Ttext 0 -o $U/_uthread $U/uthread.o $U/uthread_switch.o $(ULIB)
	$(OBJDUMP) -S $U/_uthread > $U/uthread.asm

ph: notxv6/ph.c
	gcc -o ph -g -O2 $(XCFLAGS) notxv6/ph.c -pthread

barrier: notxv6/barrier.c
	gcc -o barrier -g -O2 $(XCFLAGS) notxv6/barrier.c -pthread
endif

ifeq ($(LAB),lock)
UPROGS += \
	$U/_kalloctest\
	$U/_bcachetest
endif

ifeq ($(LAB),fs)
UPROGS += \
	$U/_bigfile
endif



ifeq ($(LAB),net)
UPROGS += \
	$U/_nettests
endif

UEXTRA=
ifeq ($(LAB),util)
	UEXTRA += user/xargstest.sh
endif


fs.img: mkfs/mkfs README $(UEXTRA) $(UPROGS)
	mkfs/mkfs fs.img README $(UEXTRA) $(UPROGS)

-include kernel/*.d user/*.d

clean: 
	rm -f *.tex *.dvi *.idx *.aux *.log *.ind *.ilg \
	*/*.o */*.d */*.asm */*.sym \
	$U/initcode $U/initcode.out $K/kernel fs.img \
	mkfs/mkfs .gdbinit \
        $U/usys.S \
	$(UPROGS) \
	ph barrier

# try to generate a unique GDB port
GDBPORT = $(shell expr `id -u` % 5000 + 25000)
# QEMU's gdb stub command line changed in 0.11
QEMUGDB = $(shell if $(QEMU) -help | grep -q '^-gdb'; \
	then echo "-gdb tcp::$(GDBPORT)"; \
	else echo "-s -p $(GDBPORT)"; fi)
ifndef CPUS
CPUS := 3
endif
ifeq ($(LAB),fs)
CPUS := 1
endif

FWDPORT = $(shell expr `id -u` % 5000 + 25999)

QEMUOPTS = -machine virt -bios none -kernel $K/kernel -m 128M -smp $(CPUS) -nographic
QEMUOPTS += -drive file=fs.img,if=none,format=raw,id=x0
QEMUOPTS += -device virtio-blk-device,drive=x0,bus=virtio-mmio-bus.0

ifeq ($(LAB),net)
QEMUOPTS += -netdev user,id=net0,hostfwd=udp::$(FWDPORT)-:2000 -object filter-dump,id=net0,netdev=net0,file=packets.pcap
QEMUOPTS += -device e1000,netdev=net0,bus=pcie.0
endif

qemu: $K/kernel fs.img
	$(QEMU) $(QEMUOPTS)

.gdbinit: .gdbinit.tmpl-riscv
	sed "s/:1234/:$(GDBPORT)/" < $^ > $@

qemu-gdb: $K/kernel .gdbinit fs.img
	@echo "*** Now run 'gdb' in another window." 1>&2
	$(QEMU) $(QEMUOPTS) -S $(QEMUGDB)

ifeq ($(LAB),net)
# try to generate a unique port for the echo server
SERVERPORT = $(shell expr `id -u` % 5000 + 25099)

server:
	python3 server.py $(SERVERPORT)

ping:
	python3 ping.py $(FWDPORT)
endif

##
##  FOR testing lab grading script
##

ifneq ($(V),@)
GRADEFLAGS += -v
endif

print-gdbport:
	@echo $(GDBPORT)

grade:
	@echo $(MAKE) clean
	@$(MAKE) clean || \
          (echo "'make clean' failed.  HINT: Do you have another running instance of xv6?" && exit 1)
	./grade-lab-$(LAB) $(GRADEFLAGS)

##
## FOR web handin
##


WEBSUB := https://nbx.proofbased.org/nbx-handin
NBX_HANDIN_URL ?= $(WEBSUB)

handin: submit-lab

submit-lab: handin-check
	@if [ -z "$(LAB)" ]; then \
		echo "Error: LAB is not set (expected conf/lab.mk or LAB=<name>)."; \
		exit 1; \
	fi
	@if [ -z "$$NBX_API_KEY" ] && [ ! -s myapi.key ]; then \
		$(MAKE) --no-print-directory myapi.key || exit 1; \
	fi
	@KEY="$${NBX_API_KEY:-$$(tr -d '[:space:]' < myapi.key)}"; \
	case "$$KEY" in \
		nbx_*) ;; \
		*) echo "Error: API key must start with 'nbx_' (delete myapi.key to re-enter)."; exit 1 ;; \
	esac; \
	TARBALL=$$(mktemp "$${TMPDIR:-/tmp}/xv6-lab-$(LAB)-XXXXXX.tar.gz"); \
	RESP=$$(mktemp "$${TMPDIR:-/tmp}/xv6-resp-XXXXXX.json"); \
	CURL_CFG=$$(mktemp "$${TMPDIR:-/tmp}/xv6-curl-XXXXXX.cfg"); \
	trap 'rm -f "$$TARBALL" "$$RESP" "$$CURL_CFG"' EXIT INT TERM; \
	chmod 600 "$$CURL_CFG"; \
	printf 'header = "X-API-Key: %s"\n' "$$KEY" > "$$CURL_CFG"; \
	git archive --format=tar.gz --output="$$TARBALL" HEAD; \
	echo "Submitting lab '$(LAB)' (commit $$(git rev-parse --short HEAD)) to $(NBX_HANDIN_URL)..."; \
	HTTP_CODE=$$(curl -sS -o "$$RESP" -w '%{http_code}' \
		-X POST "$(NBX_HANDIN_URL)/api/handin?lab=$(LAB)" \
		-K "$$CURL_CFG" \
		--data-binary "@$$TARBALL") || { \
		echo "Submission failed (network error). You can also upload manually at $(NBX_HANDIN_URL)/"; \
		exit 1; \
	}; \
	if command -v python3 >/dev/null 2>&1; then \
		printf '%s\n' \
			'import json, sys' \
			'code = int(sys.argv[1])' \
			'raw = open(sys.argv[2], encoding="utf-8", errors="replace").read()' \
			'try:' \
			'    d = json.loads(raw)' \
			'except Exception:' \
			'    print("HTTP %d\n%s" % (code, raw))' \
			'    sys.exit(1 if code >= 400 else 0)' \
			'gs = d.get("grade_sync")' \
			'if isinstance(gs, dict) and gs.get("ok"):' \
			'    sync = "synced to Open edX!"' \
			'elif gs:' \
			'    sync = "sync issue: %s" % (gs,)' \
			'else:' \
			'    sync = "-"' \
			'print("Student:  %s" % d.get("owner", "-"))' \
			'print("Lab:      %s | Status: %s (%ss)" % (d.get("lab", "-"), d.get("status", "-"), d.get("duration_s", 0)))' \
			'print("Score:    %s/%s | Progress: %s" % (d.get("score", "-"), d.get("max_score", "-"), sync))' \
			'log = d.get("log") or d.get("error") or ""' \
			'if log:' \
			'    print("\n" + log)' \
			'sys.exit(1 if code >= 400 or d.get("error") else 0)' \
		| python3 - "$$HTTP_CODE" "$$RESP"; \
	else \
		cat "$$RESP"; echo ""; \
		test "$$HTTP_CODE" -lt 400; \
	fi

handin-check:
	@if ! test -d .git; then \
		echo No .git directory, is this a git repository?; \
		false; \
	fi
	@if test "$$(git symbolic-ref HEAD)" != refs/heads/$(LAB); then \
		git branch; \
		read -p "You are not on the $(LAB) branch.  Hand-in the current branch? [y/N] " r; \
		test "$$r" = y; \
	fi
	@if ! git diff-files --quiet || ! git diff-index --quiet --cached HEAD; then \
		git status -s; \
		echo; \
		echo "You have uncomitted changes.  Please commit or stash them."; \
		false; \
	fi
	@if test -n "`git status -s`"; then \
		git status -s; \
		read -p "Untracked files will not be handed in.  Continue? [y/N] " r; \
		test "$$r" = y; \
	fi

UPSTREAM := $(shell git remote -v | grep -m 1 "xv6-labs-2021" | awk '{split($$0,a," "); print a[1]}')

tarball: handin-check
	git archive --format=tar HEAD | gzip > lab-$(LAB)-handin.tar.gz

tarball-pref: handin-check
	@SUF=$(LAB); \
	git archive --format=tar HEAD > lab-$$SUF-handin.tar; \
	git diff $(UPSTREAM)/$(LAB) > /tmp/lab-$$SUF-diff.patch; \
	tar -rf lab-$$SUF-handin.tar /tmp/lab-$$SUF-diff.patch; \
	gzip -c lab-$$SUF-handin.tar > lab-$$SUF-handin.tar.gz; \
	rm lab-$$SUF-handin.tar; \
	rm /tmp/lab-$$SUF-diff.patch; \

myapi.key:
	@echo "Get your personal NBx API key from your Lab page on https://nbx.proofbased.org"
	@echo "(or visit $(NBX_HANDIN_URL)/)."
	@printf "Paste your NBx API key (input hidden, saved to myapi.key with chmod 600): "; \
	stty -echo 2>/dev/null || true; \
	read -r k; \
	stty echo 2>/dev/null || true; \
	echo ""; \
	k=$$(printf '%s' "$$k" | tr -d '[:space:]'); \
	if printf '%s' "$$k" | grep -Eq '^nbx_[0-9a-fA-F]{32}$$'; then \
		TF=$$(mktemp "$${TMPDIR:-/tmp}/myapi.key.XXXXXX"); \
		chmod 600 "$$TF"; \
		printf '%s\n' "$$k" > "$$TF"; \
		mv -f "$$TF" $@; \
		chmod 600 $@; \
		echo "Saved API key to $@ (mode 600, gitignored)."; \
	else \
		echo "Invalid API key format. Expected 'nbx_' followed by 32 hex characters."; \
		false; \
	fi


.PHONY: handin submit-lab tarball tarball-pref clean grade handin-check nix-setup nix-qemu nix-grade nix-shell nix-clean

##
## Noisebridge Nix environment targets (macOS & Linux)
##
NIX_RUN := $(if $(IN_NIX_SHELL),,nix develop --command)

nix-setup:
	@command -v nix >/dev/null 2>&1 || { \
		echo "Installing Nix via Determinate Systems installer..."; \
		curl -fsSL https://install.determinate.systems/nix | sh -s -- install; \
		echo "Restart your shell, then re-run: make nix-setup"; \
		exit 0; \
	}
	nix develop --command sh -c 'echo "Toolchain ready: $$(which $${TOOLPREFIX}gcc) | $$(which qemu-system-riscv64)"'

nix-shell: nix-setup
	nix develop

nix-qemu: nix-setup
	$(NIX_RUN) $(MAKE) qemu

nix-grade: nix-setup
	$(NIX_RUN) $(MAKE) grade

nix-clean: clean
	rm -rf .direnv flake.lock

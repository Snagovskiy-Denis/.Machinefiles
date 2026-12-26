.PHONY: help
help:  # show this help message
	@grep -E '^[a-zA-Z0-9 -]+:.*#'  Makefile | while read -r l; do printf "\033[1;32m$$(echo $$l | cut -f 1 -d':')\033[00m:$$(echo $$l | cut -f 2- -d'#')\n"; done

.PHONY: check-dotfiles
check-dotfiles:  # dry run for install-dotfiles command
	stow */ --target="${HOME}" --simulate --verbose=1

.PHONY: install-dotfiles
install-dotfiles: check-dotfiles  # create symlinks for dotfiles
	stow */ --target="${HOME}"

.PHONY: test-install
test-install:  # install dotfiles from git index into a temporary HOME, as on a clean machine
	./test-install.sh

.PHONY: setup-credstore
setup-credstore:  # save a line of a pass entry for cron jobs, e.g. make setup-credstore entry=cronometer.com line=1
	@./setup-credstore.sh "$(entry)" "$(line)"

.PHONY: test-setup-credstore
test-setup-credstore:  # test setup-credstore with dummy secrets in a temporary HOME
	./test-setup-credstore.sh

.PHONY: install-native
install-native:  # install native packages
	pacman -S --noconfirm - < ./programs/.config/.pacman-native.list

.PHONY: install-foreign
install-foreign:  # install AUR packages using aura pacman wrapper
	aura -A --noconfirm $(cat ./programs/.config/.pacman-aur.list)

.PHONY: install-all
install-all: install-native install-foreign  # install both native and AUR packages

.PHONY: save-packages-lists
save-packages-lists:  # save current packages for later installation using the install-all command
	comm -23 <(pacman -Qqen | sort) <(pacman -Qmq | sort) > ./programs/.config/.pacman-native.list
	pacman -Qmeq > ./programs/.config/.pacman-aur.list

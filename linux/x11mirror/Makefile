CC ?= cc
CFLAGS ?= -O2 -Wall -Wextra
LIBS = -lX11 -lXcomposite -lXdamage -lXrender -lXext
PREFIX ?= $(HOME)/.local

wingman-x11mirror: wingman-x11mirror.c
	$(CC) $(CFLAGS) -o $@ $< $(LIBS)

install: wingman-x11mirror
	install -Dm755 wingman-x11mirror $(PREFIX)/bin/wingman-x11mirror
	install -Dm644 wingman-x11mirror.service $(HOME)/.config/systemd/user/wingman-x11mirror.service

clean:
	rm -f wingman-x11mirror

.PHONY: install clean

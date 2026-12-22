// SPDX-License-Identifier: GPL-2.0-only
/*
 * csum_sink.c - receiving end of "csum_test.py session", run on the board.
 *
 * Accepts one TCP connection, compares every byte with the pattern the sender
 * uses for its position, prints "bytes N bad M first F" and exits: 0 when every
 * byte is right, 1 otherwise.
 *
 * mips-lexra-linux-musl-gcc -static -Os -o csum_sink csum_sink.c
 */
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/socket.h>
#include <unistd.h>

int main(int argc, char **argv)
{
	struct sockaddr_in a = { .sin_family = AF_INET };
	unsigned long off = 0, bad = 0, first = 0;
	unsigned char buf[4096];
	int one = 1, s, c;
	ssize_t n, i;

	a.sin_port = htons(argc > 1 ? atoi(argv[1]) : 7777);
	s = socket(AF_INET, SOCK_STREAM, 0);
	setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
	if (s < 0 || bind(s, (struct sockaddr *)&a, sizeof(a)) || listen(s, 1)) {
		perror("csum_sink");
		return 2;
	}
	c = accept(s, NULL, NULL);
	while ((n = read(c, buf, sizeof(buf))) > 0) {
		for (i = 0; i < n; i++, off++) {
			if (buf[i] == (unsigned char)(off * 131 + (off >> 8) * 17 + 7))
				continue;
			if (!bad++)
				first = off;
		}
	}
	printf("bytes %lu bad %lu first %lu%s\n", off, bad, first, n < 0 ? " read error" : "");
	return bad || n < 0;
}

/* SPDX-License-Identifier: GPL-2.0-only */
/* soak.c - spare CPU: a register-only loop at SCHED_IDLE, iterations done in argv[1] seconds of wall time. */
#define _GNU_SOURCE
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec / 1e9; }
int main(int c, char **v)
{
	struct sched_param p = { 0 };
	double t0, t, d = atof(v[1]);
	unsigned long n = 0;
	if (sched_setscheduler(0, 5 /* SCHED_IDLE */, &p)) perror("sched");
	t0 = now();
	do {
		for (volatile register int i = 2000; i; i--) ;
		n++;
	} while ((t = now() - t0) < d);
	printf("%.0f\n", n / t);
	return 0;
}

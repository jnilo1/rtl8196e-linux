// SPDX-License-Identifier: GPL-2.0
/*
 * rtl8196e_csum_obs.c - observe the switch's RX checksum bits (study builds).
 *
 * For every received frame, compare the CSUM_IP_OK and CSUM_TCPUDP_OK bits of
 * the descriptor with a checksum computed in software, before GRO. The RX
 * checksum policy (rtl8196e_rx_set_csum) is not changed. Results are read from
 * /proc/rtl8196e_csum_obs; writing anything to it clears them.
 *
 *   T class ip l4 hw count	frames per class and outcome
 *   X total stored		false positives: both bits set, a checksum wrong
 *   F ...			the first false positives, with their first bytes
 *   L total stored		frames from a test sender (MAC 02:43:53:*)
 *   R ...			the first of them, one line per frame
 *
 * ip and l4: 0 wrong, 1 right, 2 not checked. hw: bit 1 CSUM_IP_OK, bit 0
 * CSUM_TCPUDP_OK. Memory is static and bounded. Writers run in NAPI on the
 * only CPU; readers see records that no longer change until a clear.
 */
#include <linux/etherdevice.h>
#include <linux/if_ether.h>
#include <linux/if_vlan.h>
#include <linux/init.h>
#include <linux/ip.h>
#include <linux/proc_fs.h>
#include <linux/seq_file.h>
#include <linux/string.h>
#include <linux/tcp.h>
#include <linux/udp.h>
#include <net/checksum.h>
#include <net/ip.h>
#include "rtl8196e_csum_obs.h"

#define OBS_RECORDS	4096
#define OBS_FP_RECORDS	32
#define OBS_HEAD	80

enum obs_class {
	OBS_NON_IP,
	OBS_VLAN,
	OBS_IPV6,
	OBS_IP_MALFORMED,	/* version, ihl or tot_len does not fit the frame */
	OBS_IP_FRAG,
	OBS_IP_OTHER,
	OBS_TCP,
	OBS_TCP_IPOPT,
	OBS_TCP_MALFORMED,	/* short segment or impossible data offset */
	OBS_UDP,
	OBS_UDP_IPOPT,
	OBS_UDP_ZERO,		/* no checksum */
	OBS_UDP_MALFORMED,
	OBS_CLASSES
};

static const char * const obs_class_name[OBS_CLASSES] = {
	"non-ip", "vlan", "ipv6", "ip-malformed", "ip-frag", "ip-other",
	"tcp", "tcp-ipopt", "tcp-malformed",
	"udp", "udp-ipopt", "udp-zero", "udp-malformed",
};

enum { OBS_BAD, OBS_GOOD, OBS_NA, OBS_RESULTS };

struct obs_rec {
	u16 len;		/* frame length without the Ethernet header */
	u16 ph_flags;
	u16 ph_reason;
	u16 ip_id;
	u16 ip_check;
	u16 l4_check;
	u8 class;
	u8 sw_ip;
	u8 sw_l4;
	u8 ph_type;
	u8 ph_tagged;
	u8 rx_idx;
	u8 mbuf_idx;
	u8 ip_summed;
	u8 tail[8];		/* the test sender ends its frames with a tag */
};

static u32 obs_count[OBS_CLASSES][OBS_RESULTS][OBS_RESULTS][4];
static struct obs_rec obs_rec[OBS_RECORDS];
static struct obs_rec obs_fp[OBS_FP_RECORDS];
static u8 obs_fp_head[OBS_FP_RECORDS][OBS_HEAD];
static u32 obs_rec_total, obs_fp_total;

/* Fill in class, sw_ip, sw_l4 and the checksum fields of @r. */
static void obs_classify(const struct sk_buff *skb, struct obs_rec *r)
{
	const struct iphdr *iph = (const struct iphdr *)skb->data;
	unsigned int hlen, l4len;
	const u8 *l4;
	__wsum sum;

	r->sw_ip = OBS_NA;
	r->sw_l4 = OBS_NA;

	if (eth_type_vlan(skb->protocol)) {
		r->class = OBS_VLAN;
		return;
	}
	if (skb->protocol == htons(ETH_P_IPV6)) {
		r->class = OBS_IPV6;
		return;
	}
	if (skb->protocol != htons(ETH_P_IP)) {
		r->class = OBS_NON_IP;
		return;
	}

	r->class = OBS_IP_MALFORMED;
	if (skb->len < sizeof(*iph))
		return;
	r->ip_id = ntohs(iph->id);
	r->ip_check = ntohs((__force __be16)iph->check);
	hlen = iph->ihl * 4;
	if (iph->version != 4 || hlen < sizeof(*iph) || skb->len < hlen)
		return;
	r->sw_ip = ip_fast_csum(iph, iph->ihl) ? OBS_BAD : OBS_GOOD;
	if (ntohs(iph->tot_len) < hlen || ntohs(iph->tot_len) > skb->len)
		return;
	if (ip_is_fragment(iph)) {
		r->class = OBS_IP_FRAG;
		return;
	}

	l4 = skb->data + hlen;
	l4len = ntohs(iph->tot_len) - hlen;
	if (iph->protocol == IPPROTO_TCP) {
		const struct tcphdr *th = (const struct tcphdr *)l4;

		r->class = OBS_TCP_MALFORMED;
		if (l4len < sizeof(*th))
			return;
		r->l4_check = ntohs((__force __be16)th->check);
		if (th->doff >= 5 && th->doff * 4 <= l4len)
			r->class = iph->ihl > 5 ? OBS_TCP_IPOPT : OBS_TCP;
	} else if (iph->protocol == IPPROTO_UDP) {
		const struct udphdr *uh = (const struct udphdr *)l4;

		r->class = OBS_UDP_MALFORMED;
		if (l4len < sizeof(*uh))
			return;
		r->l4_check = ntohs((__force __be16)uh->check);
		if (ntohs(uh->len) != l4len)
			return;
		if (!uh->check) {
			r->class = OBS_UDP_ZERO;
			return;
		}
		r->class = iph->ihl > 5 ? OBS_UDP_IPOPT : OBS_UDP;
	} else {
		r->class = OBS_IP_OTHER;
		return;
	}

	sum = csum_partial(l4, l4len, 0);
	r->sw_l4 = csum_tcpudp_magic(iph->saddr, iph->daddr, l4len,
				     iph->protocol, sum) ? OBS_BAD : OBS_GOOD;
}

/* @skb is ready for napi_gro_receive(); @ph has not been re-armed yet. */
void rtl8196e_csum_obs_rx(const struct sk_buff *skb, const struct rtl_pktHdr *ph,
			  unsigned int rx_idx, unsigned int mbuf_idx)
{
	const u8 *smac = eth_hdr(skb)->h_source;
	struct obs_rec r = {};
	unsigned int hw;

	r.len = skb->len;
	r.ph_flags = ph->ph_flags;
	r.ph_reason = ph->ph_reason;
	r.ph_type = ph->ph_type;
	r.ph_tagged = ph->ph_vlanTagged << 2 | ph->ph_LLCTagged << 1 | ph->ph_pppeTagged;
	r.rx_idx = rx_idx;
	r.mbuf_idx = mbuf_idx;
	r.ip_summed = skb->ip_summed;
	memcpy(r.tail, skb_tail_pointer(skb) - sizeof(r.tail), sizeof(r.tail));
	obs_classify(skb, &r);

	hw = r.ph_flags & (CSUM_IP_OK | CSUM_TCPUDP_OK);
	obs_count[r.class][r.sw_ip][r.sw_l4][hw]++;

	if (hw == (CSUM_IP_OK | CSUM_TCPUDP_OK) &&
	    (r.sw_ip == OBS_BAD || r.sw_l4 == OBS_BAD)) {
		if (obs_fp_total < OBS_FP_RECORDS) {
			obs_fp[obs_fp_total] = r;
			memcpy(obs_fp_head[obs_fp_total], skb_mac_header(skb),
			       min_t(unsigned int, OBS_HEAD, skb->len + ETH_HLEN));
		}
		obs_fp_total++;
	}

	if (smac[0] == 0x02 && smac[1] == 0x43 && smac[2] == 0x53) {
		if (obs_rec_total < OBS_RECORDS)
			obs_rec[obs_rec_total] = r;
		obs_rec_total++;
	}
}

/* Positions: 0 = counters, then the false positives, then the records. */
static void *obs_seq_start(struct seq_file *m, loff_t *pos)
{
	u32 fp = min_t(u32, obs_fp_total, OBS_FP_RECORDS);
	u32 rec = min_t(u32, obs_rec_total, OBS_RECORDS);

	return *pos < 1 + fp + rec ? pos : NULL;
}

static void *obs_seq_next(struct seq_file *m, void *v, loff_t *pos)
{
	++*pos;
	return obs_seq_start(m, pos);
}

static void obs_seq_stop(struct seq_file *m, void *v)
{
}

static void obs_show_rec(struct seq_file *m, char tag, const struct obs_rec *r)
{
	seq_printf(m, "%c %s %u %u %u len=%u flags=%04x reason=%04x type=%u tagged=%u id=%u ipck=%04x l4ck=%04x rx=%u mb=%u summed=%u tail=%*phN",
		   tag, obs_class_name[r->class], r->sw_ip, r->sw_l4,
		   r->ph_flags & (CSUM_IP_OK | CSUM_TCPUDP_OK), r->len,
		   r->ph_flags, r->ph_reason, r->ph_type, r->ph_tagged, r->ip_id,
		   r->ip_check, r->l4_check, r->rx_idx, r->mbuf_idx,
		   r->ip_summed, (int)sizeof(r->tail), r->tail);
}

static int obs_seq_show(struct seq_file *m, void *v)
{
	u32 fp = min_t(u32, obs_fp_total, OBS_FP_RECORDS);
	u32 n = *(loff_t *)v;
	int c, i, l, h;

	if (n > fp) {
		obs_show_rec(m, 'R', &obs_rec[n - 1 - fp]);
		seq_putc(m, '\n');
		return 0;
	}
	if (n) {
		obs_show_rec(m, 'F', &obs_fp[n - 1]);
		seq_printf(m, " head=%*phN%*phN\n", OBS_HEAD / 2, obs_fp_head[n - 1],
			   OBS_HEAD / 2, obs_fp_head[n - 1] + OBS_HEAD / 2);
		return 0;
	}

	for (c = 0; c < OBS_CLASSES; c++)
		for (i = 0; i < OBS_RESULTS; i++)
			for (l = 0; l < OBS_RESULTS; l++)
				for (h = 0; h < 4; h++)
					if (obs_count[c][i][l][h])
						seq_printf(m, "T %s %d %d %d %u\n",
							   obs_class_name[c], i, l, h,
							   obs_count[c][i][l][h]);
	seq_printf(m, "X %u %u\n", obs_fp_total, fp);
	seq_printf(m, "L %u %u\n", obs_rec_total,
		   min_t(u32, obs_rec_total, OBS_RECORDS));
	return 0;
}

static const struct seq_operations obs_seq_ops = {
	.start = obs_seq_start,
	.next = obs_seq_next,
	.stop = obs_seq_stop,
	.show = obs_seq_show,
};

static int obs_open(struct inode *inode, struct file *file)
{
	return seq_open(file, &obs_seq_ops);
}

static ssize_t obs_write(struct file *file, const char __user *buf, size_t len, loff_t *pos)
{
	/* NAPI is the only writer of the records. */
	local_bh_disable();
	memset(obs_count, 0, sizeof(obs_count));
	memset(obs_fp_head, 0, sizeof(obs_fp_head));
	obs_rec_total = 0;
	obs_fp_total = 0;
	local_bh_enable();
	return len;
}

static const struct proc_ops obs_proc_ops = {
	.proc_open = obs_open,
	.proc_read = seq_read,
	.proc_write = obs_write,
	.proc_lseek = seq_lseek,
	.proc_release = seq_release,
};

static int __init rtl8196e_csum_obs_init(void)
{
	if (!proc_create("rtl8196e_csum_obs", 0600, NULL, &obs_proc_ops))
		return -ENOMEM;
	pr_info("rtl8196e-eth: RX checksum observation build, not for production\n");
	return 0;
}
late_initcall(rtl8196e_csum_obs_init);

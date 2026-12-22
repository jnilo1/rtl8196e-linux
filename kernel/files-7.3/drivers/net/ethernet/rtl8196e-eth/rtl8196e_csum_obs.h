/* SPDX-License-Identifier: GPL-2.0 */
#ifndef RTL8196E_CSUM_OBS_H
#define RTL8196E_CSUM_OBS_H

#include <linux/skbuff.h>
#include "rtl8196e_desc.h"

#ifdef CONFIG_RTL8196E_ETH_CSUM_OBSERVE
void rtl8196e_csum_obs_rx(const struct sk_buff *skb, const struct rtl_pktHdr *ph,
			  unsigned int rx_idx, unsigned int mbuf_idx);
#else
static inline void rtl8196e_csum_obs_rx(const struct sk_buff *skb,
					const struct rtl_pktHdr *ph,
					unsigned int rx_idx, unsigned int mbuf_idx)
{
}
#endif

#endif /* RTL8196E_CSUM_OBS_H */

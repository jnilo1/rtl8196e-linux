# SPDX-License-Identifier: GPL-2.0
obj-$(CONFIG_RTL8196E_ETH) += rtl8196e_eth.o

rtl8196e_eth-y := \
	rtl8196e_main.o \
	rtl8196e_hw.o \
	rtl8196e_ring.o \
	rtl8196e_dt.o

rtl8196e_eth-$(CONFIG_RTL8196E_ETH_CSUM_OBSERVE) += rtl8196e_csum_obs.o

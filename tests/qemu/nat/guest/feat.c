/* SPDX-License-Identifier: GPL-2.0-only */
/* feat IFACE [FEATURE 0|1]... : ethtool -K and -k in 40 lines */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <net/if.h>
#include <linux/ethtool.h>
#include <linux/sockios.h>
static int s; static struct ifreq r;
static int io(void*p){r.ifr_data=p;return ioctl(s,SIOCETHTOOL,&r);}
int main(int c,char**v){ s=socket(AF_INET,SOCK_DGRAM,0); strcpy(r.ifr_name,v[1]);
 struct{struct ethtool_sset_info i;__u32 n;}q={{ETHTOOL_GSSET_INFO,0,1ull<<ETH_SS_FEATURES}}; if(io(&q)<0)return perror("sset"),1;
 int n=q.n; struct ethtool_gstrings*g=calloc(1,sizeof*g+n*32); g->cmd=ETHTOOL_GSTRINGS;g->string_set=ETH_SS_FEATURES;g->len=n; if(io(g)<0)return perror("str"),1;
 int b=(n+31)/32;
 for(int a=2;a+1<c;a+=2){ int k; for(k=0;k<n&&strcmp((char*)g->data+32*k,v[a]);k++); if(k==n)return fprintf(stderr,"no %s\n",v[a]),1;
  struct ethtool_sfeatures*f=calloc(1,sizeof*f+b*sizeof f->features[0]); f->cmd=ETHTOOL_SFEATURES;f->size=b;
  f->features[k/32].valid=1u<<k%32; f->features[k/32].requested=atoi(v[a+1])?1u<<k%32:0; if(io(f)<0)return perror("set"),1; }
 struct ethtool_gfeatures*f=calloc(1,sizeof*f+b*sizeof f->features[0]); f->cmd=ETHTOOL_GFEATURES;f->size=b; if(io(f)<0)return perror("get"),1;
 printf("%s:",v[1]); for(int k=0;k<n;k++) if(f->features[k/32].active>>k%32&1) printf(" %s",(char*)g->data+32*k); puts(""); return 0; }

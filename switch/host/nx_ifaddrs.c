/* IPv4 interface list for Horizon, the shape network.c expects.
 *
 * The console has exactly one routable address (Wi-Fi in handheld, the same
 * link when docked, possibly through a USB LAN adapter); nifm reports it and
 * its netmask.  Broadcast is derived from them. */
#include "host.h"
#include <ifaddrs.h>
#include <net/if.h>
#include <netinet/in.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <switch.h>

typedef struct {
    struct ifaddrs entry;
    struct sockaddr_in address, netmask, broadcast;
    char name[8];
} nx_ifaddrs_entry;

int getifaddrs(struct ifaddrs **out)
{
    if (!out) return -1;
    *out = NULL;

    u32 address = 0, netmask = 0xFFFFFF00u;
    if (R_FAILED(nifmGetCurrentIpAddress(&address)) || !address) return 0;
    (void)nifmGetCurrentIpConfigInfo(&address, &netmask, NULL, NULL, NULL);

    nx_ifaddrs_entry *e = (nx_ifaddrs_entry *)calloc(1, sizeof *e);
    if (!e) return -1;
    snprintf(e->name, sizeof e->name, "wlan0");
    e->address.sin_family = AF_INET;
    e->address.sin_addr.s_addr = address;
    e->netmask.sin_family = AF_INET;
    e->netmask.sin_addr.s_addr = netmask;
    e->broadcast.sin_family = AF_INET;
    e->broadcast.sin_addr.s_addr = address | ~netmask;

    e->entry.ifa_name = e->name;
    e->entry.ifa_flags = IFF_UP | IFF_RUNNING | IFF_BROADCAST | IFF_MULTICAST;
    e->entry.ifa_addr = (struct sockaddr *)&e->address;
    e->entry.ifa_netmask = (struct sockaddr *)&e->netmask;
    e->entry.ifa_broadaddr = (struct sockaddr *)&e->broadcast;
    *out = &e->entry;
    return 0;
}

void freeifaddrs(struct ifaddrs *list)
{
    if (list) free(list);
}

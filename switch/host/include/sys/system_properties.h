/* Android's __system_property_get; Horizon has no property service.  The
 * diagnostics that read it treat an empty value as "not set". */
#pragma once

static inline int __system_property_get(const char *name, char *value)
{
    (void)name;
    if (value) value[0] = 0;
    return 0;
}

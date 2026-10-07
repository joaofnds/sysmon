#include "machine.h"

#import <Foundation/Foundation.h>

int read_thermal_state(void) {
	return (int)[[NSProcessInfo processInfo] thermalState];
}

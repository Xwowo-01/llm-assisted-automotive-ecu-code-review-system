static unsigned count;
static void configure(void) { count = 4; }
static int update(unsigned request) { return (int)(count + request); }

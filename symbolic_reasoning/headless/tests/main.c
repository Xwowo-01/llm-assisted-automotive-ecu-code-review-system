static unsigned counter;
static void increment(void) { ++counter; }
int main(void)
{
    increment();
    return counter == 1U ? 0 : 1;
}

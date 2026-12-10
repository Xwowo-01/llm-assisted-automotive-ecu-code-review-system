static int threshold(double x)
{
    if (x < 1.0) return -1;
    if (x == 1.0) return 0;
    if (x > 1.0) return 1;
    return 2;
}

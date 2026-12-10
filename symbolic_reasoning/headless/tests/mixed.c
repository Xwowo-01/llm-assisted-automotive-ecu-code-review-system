/* Two threshold outcomes exercise both floating-point widths in KLEE. */
static int classify(float sample, double limit)
{
    double shifted = (double)sample + 0.5;
    if (shifted < limit) return 1;
    if (shifted == limit) return 2;
    return 3;
}

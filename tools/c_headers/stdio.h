/* Minimal stdio.h stub for CBMC on Windows (no MSVC) */
#ifndef _STDIO_H
#define _STDIO_H

#ifndef NULL
#define NULL ((void *)0)
#endif

#ifndef EOF
#define EOF (-1)
#endif

typedef struct _IO_FILE FILE;

int printf(const char *format, ...);
int fprintf(FILE *stream, const char *format, ...);
int sprintf(char *str, const char *format, ...);
int snprintf(char *str, unsigned long size, const char *format, ...);
int puts(const char *s);
int putchar(int c);
int getchar(void);
int scanf(const char *format, ...);
int sscanf(const char *str, const char *format, ...);

FILE *fopen(const char *filename, const char *mode);
int fclose(FILE *stream);
int fgetc(FILE *stream);
int fputc(int c, FILE *stream);
char *fgets(char *s, int size, FILE *stream);
int fputs(const char *s, FILE *stream);

#endif

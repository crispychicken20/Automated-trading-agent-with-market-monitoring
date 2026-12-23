#define _GNU_SOURCE
#include <dlfcn.h>
#include <time.h>
#include <stdlib.h>
#include <sys/time.h>
#include <sys/syscall.h>
#include <unistd.h>
static double b=-1,s,k;
int clock_gettime(clockid_t c, struct timespec*t){
  int r=syscall(SYS_clock_gettime,c,t);
  if(c!=CLOCK_REALTIME||!getenv("FT_BASE"))return r;
  if(b<0){s=atof(getenv("FT_START"));k=atof(getenv("FT_SCALE"));b=atof(getenv("FT_BASE"));}
  double v=b+((t->tv_sec+t->tv_nsec/1e9)-s)*k;
  t->tv_sec=(time_t)v;t->tv_nsec=(long)((v-(time_t)v)*1e9);return r;}
time_t time(time_t*p){struct timespec t;clock_gettime(CLOCK_REALTIME,&t);if(p)*p=t.tv_sec;return t.tv_sec;}
int gettimeofday(struct timeval*v,void*z){struct timespec t;clock_gettime(CLOCK_REALTIME,&t);v->tv_sec=t.tv_sec;v->tv_usec=t.tv_nsec/1000;return 0;}

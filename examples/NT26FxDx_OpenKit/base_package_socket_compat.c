/* The pinned SDK startup calls a registration function removed by the
 * alternate F6D_D. That base exposes the shared socket errno directly. */
void __wrap_Liot_SetAppSockErrnoCB(void *callback)
{
    (void)callback;
}

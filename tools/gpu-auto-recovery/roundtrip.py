
import ctypes,json,os,sys
# Only this short-lived probe gets the reduced connection pool.
if len(sys.argv)==3:
 assert sys.argv[2].startswith('GPU-') and ',' not in sys.argv[2]
 os.environ.update(CUDA_VISIBLE_DEVICES=sys.argv[2],CUDA_MODULE_LOADING='LAZY',
                   CUDA_DEVICE_MAX_CONNECTIONS='1',CUDA_DEVICE_MAX_COPY_CONNECTIONS='1')
c=ctypes;lib=c.CDLL('libcuda.so.1')
def ck(code):
 if code:raise RuntimeError('CUDA error '+str(code))
ck(lib.cuInit(0));dev=c.c_int();ck(lib.cuDeviceGetByPCIBusId(c.byref(dev),sys.argv[1].encode()))
ctx=c.c_void_p();ck(lib.cuCtxCreate_v2(c.byref(ctx),0,dev))
ptr=c.c_uint64();size=1024*1024;source=c.create_string_buffer(bytes(range(256))*(size//256));dest=c.create_string_buffer(size)
try:
 ck(lib.cuMemAlloc_v2(c.byref(ptr),c.c_size_t(size)))
 ck(lib.cuMemcpyHtoD_v2(ptr,c.cast(source,c.c_void_p),c.c_size_t(size)))
 ck(lib.cuMemcpyDtoH_v2(c.cast(dest,c.c_void_p),ptr,c.c_size_t(size)))
 assert source.raw[:size]==dest.raw
 print(json.dumps({'bdf':sys.argv[1],'bytes':size,'passed':True}))
finally:
 if ptr.value:lib.cuMemFree_v2(ptr)
 lib.cuCtxDestroy_v2(ctx)

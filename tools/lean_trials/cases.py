"""Independent contracts, red examples and reference code for host tests."""

SENSORS = {
    "adc": (
        "uint32_t millivolts(uint16_t raw, uint16_t reference)",
        "Convert a 12-bit ADC sample to millivolts. Saturate raw at 4095. Return nearest integer, ties up. reference is the full-scale mV in 0..65535.",
        "return (uint32_t)raw * reference / 4095u;",
        "uint32_t n = raw > 4095u ? 4095u : raw;\n    return (n * reference + 2047u) / 4095u;",
        "millivolts(4095,3300)==3300",
        """for(unsigned v=0;v<=65535;v+=4369)
        for(unsigned n=0;n<=65535;n+=7) {
            unsigned want = n>=4095 ? v : (unsigned)(0.5+(double)n*v/4095);
            if(millivolts((uint16_t)n,(uint16_t)v)!=want)return 22;
        }"""),
    "temperature": (
        "int16_t decode_temp(uint16_t reg)",
        "Return the signed, right-justified 12-bit two's-complement temperature count from bits 15..4. Ignore flag bits 3..0.",
        "return (int16_t)(reg >> 4);",
        "int n = reg >> 4;\n    return (int16_t)(n >= 2048 ? n - 4096 : n);",
        "decode_temp(0x1234)==291",
        """for(int i=-2048;i<2048;i++)for(int flag=0;flag<16;flag++)
        if(decode_temp((uint16_t)(16*i+flag))!=i)return 22;"""),
    "encoder": (
        "int32_t movement(uint16_t previous, uint16_t current)",
        "Return the shortest signed displacement from previous to current on a 16-bit wrapping encoder. Resolve a half-turn as -32768.",
        "return (int32_t)current - previous;",
        "int32_t d = (uint16_t)(current - previous);\n    return d > 32767 ? d - 65536 : d;",
        "movement(20,19)==-1",
        """for(int p=0;p<=65535;p+=13107)for(int d=-32768;d<32768;d++)
        if(movement((uint16_t)p,(uint16_t)(p+d))!=d)return 22;"""),
    "alarm": (
        "int hot(int active, int16_t t, int16_t low, int16_t high)",
        "Hysteresis for a heat alarm. When low < high, set at t >= high and clear at t <= low. In between, preserve active. Invalid bounds force alarm on. active is 0 or 1.",
        "return t >= high || (active && t >= low);",
        "return low >= high || t >= high || (active && t > low);",
        "hot(0,50,10,20)==1",
        """for(int l=-8;l<=8;l++)for(int h=-8;h<=8;h++)for(int t=-9;t<=9;t++)for(int a=0;a<2;a++){
        int want=l>=h ? 1 : t<=l ? 0 : t>=h ? 1 : a;
        if(hot(a,(int16_t)t,(int16_t)l,(int16_t)h)!=want)return 22;
    }"""),
}

VISION = {
    "stride": (
        "uint64_t stride(uint32_t width, uint8_t channels)",
        "For an 8-bit image return row bytes rounded up to a multiple of 64, including very wide images. A zero dimension yields zero.",
        "return ((width * channels + 63u) / 64u) * 64u;",
        "return ((uint64_t(width)*channels + 63u)/64u)*64u;",
        "stride(40,3)==128",
        """for(unsigned c=0;c<256;c++)for(unsigned n=0;n<2048;n++){
        uint32_t w=n%2 ? UINT32_MAX-n : n;
        uint64_t v=uint64_t(w)*c;
        uint64_t got=stride(w,c);
        if(got%64 || got<v || got-v>=64)return 22;
    }"""),
    "crop": (
        "uint32_t visible(int32_t x, uint32_t width, uint32_t frame)",
        "Return intersection length of [x,x+width) and [0,frame). Handle all int32/uint32 inputs without overflow.",
        "return x < 0 ? 0 : (uint32_t(x) >= frame ? 0 : (width < frame-uint32_t(x) ? width : frame-uint32_t(x)));",
        "int64_t a=x<0?0:x, b=int64_t(x)+width;\n    if(b>frame)b=frame;\n    return b>a ? uint32_t(b-a) : 0;",
        "visible(10,20,17)==7",
        """for(int x=-12;x<16;x++)for(unsigned w=0;w<17;w++)for(int f=0;f<20;f++){
        unsigned n=0;
        for(int p=0;p<f;p++)n+=p>=x && p<x+int(w);
        if(visible(x,w,f)!=n)return 22;
    }
    if(visible(INT32_MIN,UINT32_MAX,UINT32_MAX)!=2147483647u || visible(INT32_MAX,UINT32_MAX,UINT32_MAX)!=2147483648u)return 22;"""),
    "playout": (
        "uint64_t frame_us(uint32_t index, uint32_t fps)",
        "Compute presentation timestamp in microseconds as floor(index * 1000000 / fps). Return UINT64_MAX when fps=0. Avoid cumulative drift.",
        "return fps ? index * uint64_t(1000000/fps) : 0;",
        "return fps ? uint64_t(index)*1000000/fps : UINT64_MAX;",
        "frame_us(3,25)==120000",
        """if(frame_us(1,0)!=UINT64_MAX)return 22;
    for(unsigned fps=1;fps<240;fps++)for(unsigned i=0;i<1010;i++){
        unsigned n=i%2 ? UINT32_MAX-i : i;
        uint64_t want=uint64_t(n/fps)*1000000+uint64_t(n%fps)*1000000/fps;
        if(frame_us(n,fps)!=want)return 22;
    }"""),
    "sequence": (
        "bool newer(uint16_t previous, uint16_t incoming)",
        "Accept strictly forward RTP sequence numbers with 16-bit wrap and distance < 32768. Reject duplicates and ambiguous half-turns.",
        "return incoming > previous;",
        "uint16_t d=uint16_t(incoming-previous);\n    return d && d < 32768;",
        "newer(21,22)",
        """for(unsigned prev=0;prev<=65535;prev+=4369)for(unsigned d=0;d<=65535;d++)
        if(newer(prev,(prev+d)%65536)!=(d>0 && d<32768))return 22;"""),
}

SERIAL = {
    "crc": (
        "checksum(data)",
        "Return the unsigned 8-bit additive two's-complement checksum of bytes, including empty data.",
        "return -sum(data)",
        "return (-sum(data)) & 255",
        "checksum(b'') == 0",
        """for i in range(65536):
    b=i.to_bytes(2,'little')
    c=checksum(b)
    if not (0<=c<256 and (sum(b)+c)%256==0): raise SystemExit(22)"""),
    "escape": (
        "escape(data)",
        "Escape bytes 0x7e and 0x7d into 0x7d followed by the original XOR 0x20. All others unchanged. No framing. Return bytes.",
        "return data.replace(b'~',b'}^').replace(b'}',b'}]')",
        "return data.replace(b'}',b'}]').replace(b'~',b'}^')",
        "escape(b'ABC') == b'ABC'",
        """for i in range(65536):
    b=i.to_bytes(2,'big')
    want=bytearray()
    for n in b: want.extend([125,n^32] if n in (125,126) else [n])
    if type(escape(b)) is not bytes or escape(b)!=want: raise SystemExit(22)"""),
    "frames": (
        "split_frames(data)",
        "Split bytes at CRLF. Return (list of complete payloads, unconsumed bytes). Empty frames are valid, bare CR or LF is data.",
        "return data.splitlines(), b''",
        "parts=data.split(b'\\r\\n')\n    return parts[:-1], parts[-1]",
        "split_frames(b'OK\\r\\n') == ([b'OK'],b'')",
        """import itertools
for n in range(7):
    for t in itertools.product((13,10,0,97),repeat=n):
        b=bytes(t)
        frames=[]
        while b'\\r\\n' in b:
            head,_,b=b.partition(b'\\r\\n')
            frames.append(head)
        if split_frames(bytes(t))!=(frames,b):raise SystemExit(22)"""),
    "length": (
        "packet(data)",
        "Read one unsigned little-endian 16-bit length-prefixed payload from bytes. Return (payload,rest) or (None,unchanged_input) when incomplete. Length excludes prefix.",
        "if len(data)<2: return None,data\n    n=data[0]\n    return data[2:2+n],data[2+n:]",
        "n=int.from_bytes(data[:2],'little')\n    if len(data)<2+n:return None,data\n    return data[2:2+n],data[2+n:]",
        "packet(b'\\x01\\x00xy') == (b'x',b'y')",
        """for n in (0,1,2,255,256,514,65535):
    b=b'X'*n
    frame=n.to_bytes(2,'little')+b
    for k in (0,1,len(frame)-1):
        if packet(frame[:k])!=(None,frame[:k]): raise SystemExit(22)
    if packet(frame+b'R')!=(b,b'R'):raise SystemExit(22)""")
}

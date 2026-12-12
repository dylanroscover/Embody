// wide deband, middle step (glsl_bands16): constrained smoothing at 1/16 res, then recentring. "the smoothest picture
// within +-uStep/2 of the source" sinks every peak plateau to the bottom of its corridor and lifts every valley, and a
// dim glow a few 8-bit levels deep goes flat. so after the smoothing, 3 times: the mean of the correction over the
// pixel's own plateau (pixels within 1-2 codes10 of its source level in that channel, gaussian sigma 6 level px) is
// smoothed across plateaus (range-guided gaussian sigma 3, so its lift arrives as a smooth bump and puts no step back)
// and subtracted, clamped. each area keeps its own brightness; the steps between areas stay ramps.
// in0 = in1 = glsl_bandsx16 (the source's 16x16 box average, 0-1). Passes = 17: 0 starts from the source (correction
// 0); 1-4 smooth: sigma 6 across, down and clamp, sigma 3 across, down and clamp; 5-16 three recentrings of 4 passes:
// plateau mean across, down; its smoothing across, down, subtract and clamp. rgb holds the correction d = out - x16
// (0-1 units, float); while a recentring runs, alpha holds the mean being built, 8 bits a channel. the last pass writes
// d for glsl_bands4.
uniform float uStep;   // codes10; 0 = off

layout(location = 0) out vec4 fragColor;

const float CODES = 1023.0;
const float MR = 4.0;   // range of the packed mean, codes10; the mean of corrections within +-uStep/2 stays inside

float maxc(vec3 v) { return max(v.r, max(v.g, v.b)); }

vec3 source(ivec2 p) { return CODES * texelFetch(sTD2DInputs[1], p, 0).rgb; }

// three values within +-MR in one float, 8 bits each: exact, as float32 holds integers up to 2^24
float pack3(vec3 m)
{
	vec3 q = floor(clamp((m / MR * 0.5 + 0.5) * 255.0 + 0.5, 0.0, 255.0));
	return q.r * 65536.0 + q.g * 256.0 + q.b;
}

vec3 unpack3(float f)
{
	float r = floor(f / 65536.0);
	float g = floor((f - r * 65536.0) / 256.0);
	return (vec3(r, g, f - r * 65536.0 - g * 256.0) / 255.0 * 2.0 - 1.0) * MR;
}

void main()
{
	if (uStep <= 0.0 || uTDPass == 0) {
		fragColor = TDOutputSwizzle(vec4(0.0));
		return;
	}
	ivec2 p = ivec2(gl_FragCoord.xy);
	ivec2 last = textureSize(sTD2DInputs[1], 0) - 1;
	float half_ = 0.5 * uStep;
	float r = 2.0 * uStep;
	vec3 x = source(p);
	float g = maxc(x);
	// the corridor, as a correction to this texel's own source
	vec3 lo = max(x - half_, 0.0) - x;
	vec3 hi = vec3(half_);
	vec3 dp = CODES * texelFetch(sTD2DInputs[0], p, 0).rgb;
	if (uTDPass <= 4) {
		// smoothing: blur the picture (source + correction), each neighbour's correction against its own source
		float sigma = uTDPass <= 2 ? 6.0 : 3.0;
		bool down = uTDPass % 2 == 0;
		ivec2 d = down ? ivec2(0, 1) : ivec2(1, 0);
		vec3 acc = vec3(0.0);
		float wsum = 0.0;
		for (int t = -18; t <= 18; t++) {   // 3 sigma of the widest pass
			if (abs(t) > int(3.0 * sigma)) continue;
			ivec2 q = clamp(p + d * t, ivec2(0), last);
			vec3 xq = source(q);
			float w = exp(-0.5 * float(t * t) / (sigma * sigma)) * (1.0 - smoothstep(0.5 * r, r, abs(maxc(xq) - g)));
			acc += w * (xq + CODES * texelFetch(sTD2DInputs[0], q, 0).rgb);
			wsum += w;
		}
		vec3 y = acc / wsum - x;
		fragColor = TDOutputSwizzle(vec4((down ? clamp(y, lo, hi) : y) / CODES, 0.0));
		return;
	}
	int stage = (uTDPass - 5) % 4;
	ivec2 d = stage % 2 == 0 ? ivec2(1, 0) : ivec2(0, 1);
	vec3 acc = vec3(0.0);
	vec3 wsum = vec3(0.0);
	if (stage < 2) {
		// the correction's mean over the plateau: per channel, only neighbours of the same source level
		for (int t = -18; t <= 18; t++) {
			ivec2 q = clamp(p + d * t, ivec2(0), last);
			vec4 cq = texelFetch(sTD2DInputs[0], q, 0);
			vec3 w = exp(-0.5 * float(t * t) / 36.0) * (1.0 - smoothstep(1.0, 2.0, abs(source(q) - x)));
			acc += w * (stage == 0 ? CODES * cq.rgb : unpack3(cq.a));
			wsum += w;
		}
	} else {
		// that mean, smoothed across plateaus
		for (int t = -9; t <= 9; t++) {
			ivec2 q = clamp(p + d * t, ivec2(0), last);
			float w = exp(-0.5 * float(t * t) / 9.0) * (1.0 - smoothstep(0.5 * r, r, abs(maxc(source(q)) - g)));
			acc += w * unpack3(texelFetch(sTD2DInputs[0], q, 0).a);
			wsum += vec3(w);
		}
	}
	vec3 m = acc / wsum;
	if (stage == 3) {
		fragColor = TDOutputSwizzle(vec4(clamp(dp - m, lo, hi) / CODES, 0.0));
		return;
	}
	fragColor = TDOutputSwizzle(vec4(dp / CODES, pack3(m)));
}

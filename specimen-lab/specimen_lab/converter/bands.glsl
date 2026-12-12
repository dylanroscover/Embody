// wide deband, outer steps: rebuilds the wide flat bands of an 8-bit master (one level, about 4 codes10, each) into the
// ramps they were rounded from, at any brightness and colour. bands16.glsl holds the middle step and the why.
// glsl_bandsx16 (in0 = in1 = the source, Passes = 1): the source's box average at 1/16 res, for glsl_bands16.
// glsl_bands4 and glsl_bands1 (in0 = the coarser level's correction, in1 = the source, Passes = 5): 0 starts from this
// level's own source plus the coarser correction, bilinear, clamped; 1-2 blur across x, then down y and clamp, at sigma 6
// level px; 3-4 the same at sigma 3. every vertical pass clamps back to within uStep/2 of the source (its box average at
// the level), and a neighbour counts only while its brightness (max channel) is within 2*uStep of the pixel's.
// glsl_bands4 hands on its correction (out - its source); glsl_bands1 writes the picture, true black kept, alpha the
// source's. which op this is follows from the input sizes. values are 0-1 (codes10 / 1023); a correction can be
// negative, so glsl_bandsx16 and glsl_bands4 are float. alpha carries the guide (max channel) between passes.
uniform float uStep;   // codes10; 0 = off

layout(location = 0) out vec4 fragColor;

const float CODES = 1023.0;
const float SIGMA[2] = float[](6.0, 3.0);

float maxc(vec3 v) { return max(v.r, max(v.g, v.b)); }

// the source's box average over output pixel p's footprint, codes10: bilinear taps at texel corners, exact for
// integer size ratios; at full res the texel itself
vec3 footprint(ivec2 p, vec2 ratio, vec2 size1)
{
	if (ratio.x < 1.5)
		return CODES * texelFetch(sTD2DInputs[1], p, 0).rgb;
	ivec2 n = ivec2(ceil(0.5 * ratio));
	vec2 stride = ratio / vec2(n);
	vec3 acc = vec3(0.0);
	for (int j = 0; j < 8; j++) {   // up to 16 px per axis at 2 px per tap
		if (j >= n.y) break;
		for (int i = 0; i < 8; i++) {
			if (i >= n.x) break;
			acc += texture(sTD2DInputs[1], (vec2(p) * ratio + (vec2(i, j) + 0.5) * stride) / size1).rgb;
		}
	}
	return CODES * acc / float(n.x * n.y);
}

void main()
{
	ivec2 p = ivec2(gl_FragCoord.xy);
	vec2 size = uTDOutputInfo.res.zw;
	vec2 size1 = vec2(textureSize(sTD2DInputs[1], 0));
	vec2 ratio = size1 / size;
	bool full = ratio.x < 1.5;
	// glsl_bandsx16; glsl_bands1's later passes also see a full-size in0, but their output is not smaller than the source
	if (!full && textureSize(sTD2DInputs[0], 0) == ivec2(size1)) {
		fragColor = TDOutputSwizzle(vec4(footprint(p, ratio, size1) / CODES, 1.0));
		return;
	}
	if (uStep <= 0.0 && full) {
		fragColor = TDOutputSwizzle(texelFetch(sTD2DInputs[1], p, 0));
		return;
	}
	float half_ = 0.5 * uStep;
	if (uTDPass == 0) {
		// the coarse correction on this level's own source: starting from the upsampled coarse picture instead would
		// lift the dark gaps between thin bright streaks to their bound
		vec3 x = footprint(p, ratio, size1);
		vec3 y = clamp(x + CODES * texture(sTD2DInputs[0], (vec2(p) + 0.5) / size).rgb, max(x - half_, 0.0), x + half_);
		fragColor = TDOutputSwizzle(vec4(y / CODES, maxc(x) / CODES));
		return;
	}
	int k = (uTDPass - 1) / 2;
	bool down = (uTDPass - 1) % 2 == 1;
	float sigma = SIGMA[k];
	int reach = int(3.0 * sigma);
	ivec2 d = down ? ivec2(0, 1) : ivec2(1, 0);
	ivec2 last = ivec2(size) - 1;
	vec4 c = texelFetch(sTD2DInputs[0], p, 0);
	float r = 2.0 * uStep;
	vec3 acc = vec3(0.0);
	float wsum = 0.0;
	for (int t = -18; t <= 18; t++) {   // 3 sigma of the widest pass
		if (abs(t) > reach) continue;
		vec4 q = texelFetch(sTD2DInputs[0], clamp(p + d * t, ivec2(0), last), 0);
		float w = exp(-0.5 * float(t * t) / (sigma * sigma)) * (1.0 - smoothstep(0.5 * r, r, CODES * abs(q.a - c.a)));
		acc += w * q.rgb;
		wsum += w;
	}
	vec3 y = CODES * acc / wsum;   // the pixel itself always counts in full, so wsum >= 1
	if (!down) {
		fragColor = TDOutputSwizzle(vec4(y / CODES, c.a));
		return;
	}
	vec3 x = footprint(p, ratio, size1);
	y = clamp(y, max(x - half_, 0.0), x + half_);
	if (uTDPass == 4) {
		if (!full) {   // glsl_bands4: the correction, for glsl_bands1's start
			fragColor = TDOutputSwizzle(vec4((y - x) / CODES, 1.0));
			return;
		}
		vec4 s = texelFetch(sTD2DInputs[1], p, 0);
		// true black stays black, as in every stage of the chain
		y = mix(x, y, smoothstep(0.0, 2.0, maxc(x)));
		fragColor = TDOutputSwizzle(vec4(y / CODES, s.a));
		return;
	}
	fragColor = TDOutputSwizzle(vec4(y / CODES, c.a));
}

// final pass: filter-design.md rev 3, sections 4-6, in 10-bit code units (codes10).
// two-path luma sharpen blended by tensor coherence, soft clamp with no bright overshoot,
// shadow fade, then luma-only TPDF blue-noise dither. black (0) stays exactly black.
// in0 = deband, in1 = luma (Y', G1, G2), in2 = tensor (half res), in3 = ratio energies,
// in4 = blue-noise tile (r: dither). out = rgba16fixed, alpha from in0.
uniform float uEdgeAmt;       // ke
uniform float uTexAmt;        // kt
uniform float uDejag;         // kaa
uniform float uFlat;          // kf
uniform float uDarkOver;      // od, fraction of the 3x3 luma range
uniform float uShadowFade;    // ylo, 0-1 luma
uniform float uNoiseSigma;    // sn, codes10
uniform vec2 uCoh;            // c0, c1
uniform vec2 uEdgeGate;       // ea, eb (x sn)
uniform vec2 uTexGate;        // ga, gb (x sn)
uniform vec2 uRatioGate;      // r0, r1
uniform float uCoring;        // x sn
uniform int uDitherMode;      // 0 off, 1 10-bit, 2 8-bit
uniform float uDitherAmp;     // in LSB of the dither mode's depth
uniform int uDitherAnimate;   // 0 static, 1 a new pattern each frame
uniform int uFrame;
uniform float uDitherOffset;  // codes10; 0.5 when the encoder truncates instead of rounding

layout(location = 0) out vec4 fragColor;

const float CODES = 1023.0;
// design section 9 allows 4 codes10 of dark overshoot; 1 of them is left for the +-1 LSB10 dither
const float DARK_CAP = 3.0;

float maxc(vec3 v) { return max(v.r, max(v.g, v.b)); }
float minc(vec3 v) { return min(v.r, min(v.g, v.b)); }

// soft coring: x well above the threshold, cubic below it
float core(float x, float c2) { return x * x * x / (x * x + c2); }

// bilinear luma at a pixel-space point
float lumaAt(vec2 x, vec2 size)
{
	return CODES * textureLod(sTD2DInputs[1], clamp(x, vec2(0.5), size - 0.5) / size, 0.0).r;
}

// uniform [0,1) to a triangular pdf on [-1,1]: the inverse cdf, monotonic, so the blue-noise order survives
float triangular(float v)
{
	float o = 2.0 * v - 1.0;
	return sign(o) * (1.0 - sqrt(1.0 - abs(o)));
}

void main()
{
	vec2 size = uTDOutputInfo.res.zw;
	ivec2 isize = ivec2(size);
	ivec2 p = ivec2(gl_FragCoord.xy);
	vec4 src = texelFetch(sTD2DInputs[0], p, 0);
	vec3 rgb = CODES * src.rgb;

	// 3x3 ranges: Y' bounds the clamp, G1 measures texture activity
	vec3 l = vec3(0.0);
	float mx = -1e9, mn = 1e9, gmx = -1e9, gmn = 1e9;
	for (int j = -1; j <= 1; j++)
		for (int i = -1; i <= 1; i++) {
			vec3 t = CODES * texelFetch(sTD2DInputs[1], clamp(p + ivec2(i, j), ivec2(0), isize - 1), 0).rgb;
			mx = max(mx, t.x); mn = min(mn, t.x);
			gmx = max(gmx, t.y); gmn = min(gmn, t.y);
			if (i == 0 && j == 0) l = t;
		}
	// lowercase: TD 2025.33230's shader preamble defines G2 as a constant
	float y = l.x, g1 = l.y, g2 = l.z;
	float sn = max(uNoiseSigma, 0.5);   // keeps the gate edges apart on noise-free input

	// structure tensor: strength, coherence, across-edge normal n, along-edge t
	vec3 J = textureLod(sTD2DInputs[2], gl_FragCoord.xy / size, 0.0).xyz;
	float tr = J.x + J.y;
	float df = sqrt((J.x - J.y) * (J.x - J.y) + 4.0 * J.z * J.z);
	float coh = df * df / ((tr + 1e-6) * (tr + 1e-6));
	float th = 0.5 * atan(2.0 * J.z, J.x - J.y + 1e-12);   // atan(0, 0) is undefined
	vec2 n = vec2(cos(th), sin(th));
	vec2 t = vec2(-n.y, n.x);

	// edge path: 7 samples across the edge, each the mean of 2 taps 0.75 px along it, filtered by
	// [-1 -6 1 12 1 -6 -1]/64 = cos^2 - cos^6 (peak 0.225 c/px, zero at DC and Nyquist), peak scaled to 1
	float pr[7];
	for (int s = -3; s <= 3; s++) {
		vec2 c = gl_FragCoord.xy + float(s) * n;
		pr[s + 3] = 0.5 * (lumaAt(c + 0.75 * t, size) + lumaAt(c - 0.75 * t, size));
	}
	float e = (12.0 * pr[3] + pr[2] + pr[4] - 6.0 * (pr[1] + pr[5]) - pr[0] - pr[6]) / (64.0 * 0.3849);

	// gates (section 5): edges by strength and coherence, texture by activity and fine/mid ratio
	float ge = smoothstep(uEdgeGate.x * sn, uEdgeGate.y * sn, sqrt(0.5 * (tr + df)));
	float we = smoothstep(uCoh.x, uCoh.y, coh);
	vec2 en = texelFetch(sTD2DInputs[3], p, 0).rg;
	float rho = en.x / max(en.y, 1e-3);
	float gt = smoothstep(uTexGate.x * sn, uTexGate.y * sn, gmx - gmn)
	         * (1.0 - smoothstep(uRatioGate.x, uRatioGate.y, rho));
	float c2 = uCoring * uCoring * sn * sn;
	// flat cleanup only where both gates are closed and the fine energy (en.x) is at noise level,
	// so real 1 px detail keeps its contrast
	float calm = (1.0 - max(gt, we * ge)) * (1.0 - smoothstep(2.0 * sn, 4.0 * sn, en.x));

	float dl = mix(uTexAmt * gt * core(g1 - g2, c2), uEdgeAmt * ge * core(e, c2), we)
	         + uDejag * we * ge * (pr[3] - y)
	         - uFlat * calm * (y - g1);

	// soft clamp into the 3x3 luma range: never above the max; below the min by at most od of the
	// range and at most DARK_CAP
	float up = mx - y + 1e-5;
	float lo = y - mn + min(uDarkOver * (mx - mn), DARK_CAP) + 1e-5;
	dl = dl > 0.0 ? up * tanh(min(dl / up, 15.0)) : -lo * tanh(min(-dl / lo, 15.0));
	dl *= smoothstep(0.0, max(uShadowFade * CODES, 1e-3), g1);
	dl *= smoothstep(0.0, 2.0, maxc(rgb));   // true black stays black
	// a channel clipped at 0 or 1023 would turn the luma change into a chroma shift on saturated colours
	dl = clamp(dl, -minc(rgb), CODES - maxc(rgb));
	vec3 o = rgb + dl;                       // luma only: the same change in R', G' and B'

	// dither: TPDF in luma only, faded out at true black and true white. a single channel already at
	// 0 or 1023 clips it, which biases that channel by +1/6 LSB on average
	float v = texelFetch(sTD2DInputs[4], p % textureSize(sTD2DInputs[4], 0), 0).r;
	// golden-ratio steps (integer form, exact at any frame) keep every frame blue
	v = fract(v + float(uint(uFrame * uDitherAnimate) * 2654435769u) * (1.0 / 4294967296.0));
	float lsb = uDitherMode == 2 ? CODES / 255.0 : 1.0;
	float d = uDitherMode == 0 ? 0.0 : uDitherAmp * lsb * triangular(v);
	float f = smoothstep(0.0, 2.0, maxc(o)) * smoothstep(0.0, 2.0, CODES - minc(o));
	o += (d + uDitherOffset) * f;

	fragColor = TDOutputSwizzle(vec4(clamp(o / CODES, 0.0, 1.0), src.a));
}

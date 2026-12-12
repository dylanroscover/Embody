// deband: filter-design.md rev 3, section 3. values are 10-bit codes (codes10).
// iteration i averages 4 taps at quarter turns, at a blue-noise angle and a distance of
// uRadius*i*u; the pixel moves toward that mean unless they differ by more than T/sqrt(i)
// in Y', Cb or Cr.
// symmetric taps leave linear ramps unchanged. alpha passes through.
// in0 = source (rgba16fixed), in1 = blue-noise tile (b: angle, a: distance; r is the dither's)
uniform float uEnable;      // 0 or 1
uniform float uThreshold;   // T, codes10
uniform float uRadius;      // R, px
uniform int uIterations;    // 0..3

layout(location = 0) out vec4 fragColor;

const float CODES = 1023.0;
const vec3 LUMA709 = vec3(0.2126, 0.7152, 0.0722);

float maxc(vec3 v) { return max(v.r, max(v.g, v.b)); }

// largest change in Y', Cb or Cr (BT.709): the source was posterized there, and a one-code
// 8-bit chroma step moves B' by 7.4 codes10, past T when measured in R'G'B'
float stepYCC(vec3 d)
{
	float y = dot(d, LUMA709);
	return max(abs(y), max(abs(d.b - y) / 1.8556, abs(d.r - y) / 1.5748));
}

vec3 tap(ivec2 p, ivec2 size)
{
	return CODES * texelFetch(sTD2DInputs[0], clamp(p, ivec2(0), size - 1), 0).rgb;
}

void main()
{
	ivec2 size = textureSize(sTD2DInputs[0], 0);
	ivec2 bnSize = textureSize(sTD2DInputs[1], 0);
	ivec2 p = ivec2(gl_FragCoord.xy);
	vec4 s = texelFetch(sTD2DInputs[0], p, 0);
	vec3 c0 = CODES * s.rgb;
	vec3 c = c0;
	for (int i = 1; i <= 3; i++) {
		if (i > uIterations) break;
		// another texel per iteration decorrelates the iterations; nothing changes over time
		vec2 bn = texelFetch(sTD2DInputs[1], (p + ivec2(19, 37) * i) % bnSize, 0).ba;
		float a = 6.2831853 * bn.x;
		ivec2 o = ivec2(round(uRadius * float(i) * bn.y * vec2(cos(a), sin(a))));
		vec3 m = 0.25 * (tap(p + o, size) + tap(p - o, size)
		               + tap(p + ivec2(-o.y, o.x), size) + tap(p + ivec2(o.y, -o.x), size));
		float t = max(uThreshold, 0.01) / sqrt(float(i));
		c = mix(c, m, 1.0 - smoothstep(0.6 * t, t, stepYCC(m - c)));
	}
	// true black stays black: neighbours never lift a black pixel
	c = mix(c0, c, uEnable * smoothstep(0.0, 2.0, maxc(c0)));
	fragColor = TDOutputSwizzle(vec4(c / CODES, s.a));
}

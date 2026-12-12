// luma: filter-design.md rev 3, sections 4-5. Y' = BT.709 luma of the gamma-encoded R'G'B',
// G1 = gaussian(Y', sigma 1.0), G2 = gaussian(Y', sigma 2.2), separable over Passes = 2:
// pass 0 filters across x, pass 1 down y. out = (Y', G1, G2, 1) on the 0-1 scale.
// in0 = deband
layout(location = 0) out vec4 fragColor;

const vec3 LUMA709 = vec3(0.2126, 0.7152, 0.0722);
const vec2 VAR = vec2(1.0, 2.2 * 2.2);   // sigma^2 of G1, G2

void main()
{
	ivec2 size = textureSize(sTD2DInputs[0], 0);
	ivec2 p = ivec2(gl_FragCoord.xy);
	ivec2 d = uTDPass == 0 ? ivec2(1, 0) : ivec2(0, 1);
	float y = 0.0;
	vec2 g = vec2(0.0), w = vec2(0.0);
	for (int k = -7; k <= 7; k++) {   // 3.2 sigma of G2
		vec4 t = texelFetch(sTD2DInputs[0], clamp(p + d * k, ivec2(0), size - 1), 0);
		vec2 v = uTDPass == 0 ? vec2(dot(t.rgb, LUMA709)) : t.gb;
		if (k == 0) y = uTDPass == 0 ? v.x : t.r;
		vec2 wk = exp(-0.5 * float(k * k) / VAR);
		g += wk * v;
		w += wk;
	}
	fragColor = TDOutputSwizzle(vec4(y, g / w, 1.0));
}

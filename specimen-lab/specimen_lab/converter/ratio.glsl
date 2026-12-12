// fine and mid energies for the texture gate: filter-design.md rev 3, section 5, in codes10.
// final.glsl forms rho = box5(|Y' - G1|) / box5(|G1 - G2|). Passes = 2: pass 0 boxes across x,
// pass 1 down y. out = (fine, mid) as rg16float. in0 = luma
layout(location = 0) out vec4 fragColor;

const float CODES = 1023.0;

void main()
{
	ivec2 size = textureSize(sTD2DInputs[0], 0);
	ivec2 p = ivec2(gl_FragCoord.xy);
	ivec2 d = uTDPass == 0 ? ivec2(1, 0) : ivec2(0, 1);
	vec2 e = vec2(0.0);
	for (int k = -2; k <= 2; k++) {
		vec4 t = texelFetch(sTD2DInputs[0], clamp(p + d * k, ivec2(0), size - 1), 0);
		e += uTDPass == 0 ? CODES * abs(t.rg - t.gb) : t.rg;
	}
	fragColor = TDOutputSwizzle(vec4(0.2 * e, 0.0, 1.0));
}

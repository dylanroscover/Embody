// structure tensor: filter-design.md rev 3, section 4. half resolution, 10-bit code units,
// rgba32float (16F underflows on weak edges). Passes = 3:
// pass 0: Scharr gradient of G1 at the 4 full-res pixels under each half-res pixel, mean of
//         (gx^2, gy^2, gx*gy); passes 1-2: gaussian of uRho (full-res px) across x, then y.
// out = (Jxx, Jyy, Jxy, 1). in0 = luma (G1 in g)
uniform float uRho;   // full-res px

layout(location = 0) out vec4 fragColor;

const float CODES = 1023.0;

void main()
{
	ivec2 size = textureSize(sTD2DInputs[0], 0);
	ivec2 q = ivec2(gl_FragCoord.xy);
	if (uTDPass == 0) {
		float g[16];   // G1 on the 4x4 full-res block around the 2x2 under q
		ivec2 b = 2 * q - 1;
		for (int j = 0; j < 4; j++)
			for (int i = 0; i < 4; i++)
				g[j * 4 + i] = CODES * texelFetch(sTD2DInputs[0], clamp(b + ivec2(i, j), ivec2(0), size - 1), 0).g;
		vec3 J = vec3(0.0);
		for (int j = 1; j <= 2; j++)
			for (int i = 1; i <= 2; i++) {
				// scharr scaled so a ramp of slope 1 code/px reads 1
				float gx = (3.0 * (g[(j + 1) * 4 + i + 1] - g[(j + 1) * 4 + i - 1])
				          + 10.0 * (g[j * 4 + i + 1] - g[j * 4 + i - 1])
				          + 3.0 * (g[(j - 1) * 4 + i + 1] - g[(j - 1) * 4 + i - 1])) / 32.0;
				float gy = (3.0 * (g[(j + 1) * 4 + i + 1] - g[(j - 1) * 4 + i + 1])
				          + 10.0 * (g[(j + 1) * 4 + i] - g[(j - 1) * 4 + i])
				          + 3.0 * (g[(j + 1) * 4 + i - 1] - g[(j - 1) * 4 + i - 1])) / 32.0;
				J += vec3(gx * gx, gy * gy, gx * gy);
			}
		fragColor = TDOutputSwizzle(vec4(0.25 * J, 1.0));
		return;
	}
	// the 2x2 mean already spreads each axis by a quarter px^2
	float s = 0.5 * sqrt(max(uRho * uRho - 0.25, 0.01));   // half-res px
	ivec2 d = uTDPass == 1 ? ivec2(1, 0) : ivec2(0, 1);
	vec3 J = vec3(0.0);
	float w = 0.0;
	for (int k = -4; k <= 4; k++) {   // covers uRho up to 2.7 px
		float wk = exp(-0.5 * float(k * k) / (s * s));
		J += wk * texelFetch(sTD2DInputs[0], clamp(q + d * k, ivec2(0), size - 1), 0).xyz;
		w += wk;
	}
	fragColor = TDOutputSwizzle(vec4(J / w, 1.0));
}

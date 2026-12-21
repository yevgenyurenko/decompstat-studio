# Third-Party Notices

`decompstat-studio` bundles or depends on the following permissive open-source software and public-domain demonstration fixtures. No GPL-3.0 or AmberTools22 GB8 components are bundled or imported.

---

## 1. 3Dmol.js (Bundled Locally)

- **Bundled file:** `src/decompstat_studio/assets/3Dmol-min.js` (645,699 bytes)
- **SHA-256:** `c4fd196937c3a2d3893c5c027c2c7cbf2a8677a74c95d11e16b34867290ad867`
- **Version / Build Provenance:** `3dmol v3.0.0` (Git `3.0.0-22-g5d569687`, upstream commit `5d569687e18daca0846aba4daf975776a8553e7e`, retrieved from `https://3dmol.org/build/3Dmol-min.js`)
- **Upstream Repository:** https://github.com/3dmol/3Dmol.js
- **Citation:** Rego N., Koes D. (2015) *Bioinformatics* 31(8):1322–1324.
- **License:** BSD-3-Clause (upstream commit `5d569687e18daca0846aba4daf975776a8553e7e` verbatim text below):

```text
3Dmol.js incorporates code from GLmol, Three.js, and jQuery and
is licensed under a BSD-3-Clause license.

* 3Dmol.js
	Copyright (c) 2014, University of Pittsburgh and contributors
	All rights reserved.

	Redistribution and use in source and binary forms, with or without 
	modification, are permitted provided that the following conditions are met:

	1. Redistributions of source code must retain the above copyright 
	notice, this list of conditions and the following disclaimer.

	2. Redistributions in binary form must reproduce the above copyright 
	notice, this list of conditions and the following disclaimer in the 
	documentation and/or other materials provided with the distribution.

	3. Neither the name of the copyright holder nor the names of its 
	contributors may be used to endorse or promote products derived from 
	this software without specific prior written permission.

	THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS 
	"AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT 
	LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A 
	PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
	HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, 
	SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED 
	TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR 
	PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF 
	LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING 
	NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS 
	SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

* GLmol
 GLmol - Molecular Viewer on WebGL/Javascript (0.47)
  (C) Copyright 2011-2012, biochem_fan
      License: dual license of MIT or LGPL3

  Contributors:
    Robert Hanson for parseXYZ, deferred instantiation



* Three.js 
     https://github.com/mrdoob/three.js

     Copyright (c) 2010-2012 three.js Authors. All rights reserved.

     Permission is hereby granted, free of charge, to any person obtaining a copy
     of this software and associated documentation files (the "Software"), to deal
     in the Software without restriction, including without limitation the rights
     to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
     copies of the Software, and to permit persons to whom the Software is
     furnished to do so, subject to the following conditions:

     The above copyright notice and this permission notice shall be included in
     all copies or substantial portions of the Software.

     THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
     IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
     FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
     AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
     LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
     OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
     THE SOFTWARE.

* jQuery
     http://jquery.org/

     Copyright (c) 2011 John Resig

     Permission is hereby granted, free of charge, to any person obtaining
     a copy of this software and associated documentation files (the
     "Software"), to deal in the Software without restriction, including
     without limitation the rights to use, copy, modify, merge, publish,
     distribute, sublicense, and/or sell copies of the Software, and to
     permit persons to whom the Software is furnished to do so, subject to
     the following conditions:

     The above copyright notice and this permission notice shall be
     included in all copies or substantial portions of the Software.

     THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
     EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
     MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
     NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE
     LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION
     OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION
     WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

---

## 2. Runtime Python & UI Dependencies

- **DecompStat (`decompstat==1.0.1`)** — MIT License — DOI `10.5281/zenodo.23954247` — https://github.com/yevgenyurenko/decompstat
- **Panel & Bokeh (HoloViz / Bokeh Contributors)** — BSD-3-Clause (including locally bundled Tabulator `MIT` and Luxon `MIT` assets shipped inside Panel)
- **NumPy, SciPy, pandas, psutil** — BSD-3-Clause
- **PyYAML** — MIT License

---

## 3. Bundled Demonstration Structure

- **Files:** `src/decompstat_studio/demo_data/1PPB.pdb` (mirrored in `examples/thrombin_1ppb/1PPB.pdb`)
- **Source:** RCSB Protein Data Bank entry `1PPB` (Bode et al., 1989)
- **License:** CC0 1.0 Universal Public Domain Dedication
- **Note:** `thrombin_1ppb_decomp.csv` and `thrombin_1ppb_meta.yaml` are synthetic AR(1) demonstration fixtures created specifically for DecompStat Studio (MIT License).

---

## 4. Bundled Native-Import Test Fixtures (Source Distribution / Test Suite Only)

- **File:** `tests/fixtures/native_import/real_zenodo20695206_FINAL_DECOMP_MMPBSA.dat` (`358,183` bytes, SHA-256 `fb1916ed0f758468a4ec171a661adcbb7b5903b7da0af18ab71a1d71d54e698a`)
  - **Source:** Xiuru Wang, Zenodo record `20695206` (`https://doi.org/10.5281/zenodo.20695206`), unmodified real AMBER 24 averaged-only pairwise decomposition summary used strictly as a fail-closed negative test fixture.
  - **License:** Creative Commons Attribution 4.0 International (`CC-BY-4.0`)
- **Synthetic fixtures:** `tests/fixtures/native_import/synthetic_*.{csv,dat}`, `example_expected_*`, `README.md`, `manifest.json`, `SHA256SUMS.txt` (`CC0-1.0`). No unlicensed third-party per-frame outputs are redistributed.

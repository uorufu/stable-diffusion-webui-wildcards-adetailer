import os
import random
import gradio as gr
from modules import scripts, shared

WC_DIR = shared.cmd_opts.wildcards_dir or os.path.join(scripts.basedir(), "wildcards")


class BColors:
    OK = "\033[92m"
    YELLOW = "\033[93m"
    RESET = "\033[0m"
    RED = "\033[91m"
    PURPLE = "\033[35m"
    CYAN = "\033[36m"


class WildcardsScript(scripts.Script):
    def __init__(self):
        self.cache = {}
        self.anchor_seed = None
        self.current_seed = None
        self.cont_index = 0
        self.total_batch_size = 0
        self.batch_p = None
        self.ad_tab_map = {}
        self.ad_meta_entries = []

    def title(self):
        return "Wildcards with Adetailer Support"

    def show(self, is_img2img):
        return scripts.AlwaysVisible

    def ui(self, is_img2img):
        elem_prefix = ("img2img_" if is_img2img else "txt2img_")
        with gr.Row(elem_id=elem_prefix + "wildcard_adetailer_row"):
            with gr.Accordion("Wildcards for Adetailer", open=False, elem_id=elem_prefix + "wildcard_adetailer_accordion"):
                with gr.Row():
                    lock_enabled = gr.Checkbox(scale=2, label="Enable lock", value=False, elem_id=elem_prefix + "wildcard_lock_enabled")
                with gr.Row():
                    lock_seed = gr.Number(scale=1, label="Seed", value=0, visible=False, elem_id=elem_prefix + "wildcard_lock_seed")
                with gr.Row():
                    lock_method = gr.Radio(["Unlock", "Lock"], scale=1, label="Partial Unlock (lock all except:) or Lock (unlock all except:) Method", value="Unlock", visible=False, elem_id=elem_prefix + "wildcard_lock_method")
                    lock_tiers = gr.Textbox(scale=2, label="Specified Tiers", value="#,#,#...", visible=False, elem_id=elem_prefix + "wildcard_lock_tiers")
                with gr.Row():
                    outer_sep = gr.Textbox(label="Outer Separator", value="__", elem_id=elem_prefix + "wildcard_outer_sep")
                    inner_sep = gr.Textbox(label="Inner Separator", value="_", elem_id=elem_prefix + "wildcard_inner_sep")
                    iter_sym = gr.Textbox(label="Iteration Symbol", value="$", elem_id=elem_prefix + "wildcard_iter_sym")

        outs = [lock_seed, lock_method, lock_tiers]
        lock_enabled.change(fn=lambda val: [gr.update(visible=val) for _ in outs], inputs=[lock_enabled], outputs=outs)
        return [lock_enabled, lock_seed, outer_sep, inner_sep, iter_sym, lock_method, lock_tiers]

#####################################################################

    def process(self, p, lock_enabled, lock_seed, outer_sep, inner_sep, iter_sym, lock_method, lock_tiers):
        kind = self._classify(p)
        print(f"{BColors.YELLOW}[*] Script pass type: {kind}{BColors.RESET}")
        config = {
            'outer_sep': outer_sep, 'inner_sep': inner_sep, 'iter_sym': iter_sym,
            'lock_enabled': lock_enabled, 'lock_seed': lock_seed,
            'lock_method': lock_method, 'lock_tiers': [t.strip() for t in lock_tiers.split(",")]
        }
        prompt_map = [
            ('pos',    p.all_prompts,                             BColors.OK),
            ('neg',    p.all_negative_prompts,                    BColors.RED),
            ('hr_pos', getattr(p, 'all_hr_prompts', None),        BColors.CYAN),
            ('hr_neg', getattr(p, 'all_hr_negative_prompts', None), BColors.PURPLE),
        ]
        raw_ad = None
        if kind == 'ad':
            raw_ad = ("\n".join(p.all_prompts) if p.all_prompts else None,
                      "\n".join(p.all_negative_prompts) if p.all_negative_prompts else None)
        if kind == 'batch':
            self.cache = {}
            self.anchor_seed = self.current_seed = p.all_seeds[0]
            self.total_batch_size = p.n_iter * p.batch_size
            self.batch_p = p
            self.cont_index = 0
            self.ad_tab_map = {}
            self.ad_meta_entries = []
            p._wc_done = True
            self.raw_by_image = {"pos": {}, "neg": {}, "hr_pos": {}, "hr_neg": {}}
            for key, lst in (
                ("pos",    p.all_prompts),
                ("neg",    p.all_negative_prompts),
                ("hr_pos", getattr(p, 'all_hr_prompts', None)),
                ("hr_neg", getattr(p, 'all_hr_negative_prompts', None)),
            ):
                if lst:
                    self.raw_by_image[key] = {i: lst[i] for i in range(len(lst))}
            print(f"{BColors.YELLOW}[N] Normal [T] Tiered [I] Iterative [L] Locked "
                  f"{BColors.OK}[*] POS {BColors.RED}[*] NEG {BColors.CYAN}[*] HR POS "
                  f"{BColors.PURPLE}[*] HR NEG{BColors.RESET}")
            print(f"{BColors.YELLOW}[*] Batchsize: {self.total_batch_size}{BColors.RESET}")
        elif kind == 'continuation':
            j = self.cont_index
            idx = min(self.cont_index + 1, len(p.all_seeds) - 1)
            self.cont_index += 1
            self.current_seed = p.all_seeds[idx]
            if self.batch_p is not None:
                for adkey, value in self.ad_meta_entries: 
                    self.batch_p.extra_generation_params[adkey] = value
                attrs = {"pos": "all_prompts", "neg": "all_negative_prompts",
                         "hr_pos": "all_hr_prompts", "hr_neg": "all_hr_negative_prompts"}
                for key, raw_map in self.raw_by_image.items():
                    raw = raw_map.get(j)
                    if not raw or not self._has_active_wildcard(raw, config['outer_sep'], config['inner_sep'], config['iter_sym']):
                        continue
                    if key in ("hr_pos", "hr_neg"):
                        seed = self.batch_p.all_seeds[j] if self.batch_p.all_seeds and j < len(self.batch_p.all_seeds) else self.anchor_seed
                        offset = seed - (self.anchor_seed if self.anchor_seed is not None else seed)
                        color = BColors.CYAN if key == "hr_pos" else BColors.PURPLE
                        base = self.process_single_prompt(raw, seed, offset, config, color)
                    else:
                        base = None
                    for holder in (self.batch_p, p):
                        target = getattr(holder, attrs[key], None)
                        if raw and target and j < len(target):
                            text = base if base is not None else target[j]
                            target[j] = self._with_raw_section(text, key, raw)
                    if key == "pos":
                        if self.batch_p.all_prompts and j < len(self.batch_p.all_prompts):
                            self.batch_p.prompt = self.batch_p.all_prompts[j]
                        if p.all_prompts and j < len(p.all_prompts):
                            p.prompt = p.all_prompts[j]
            return

        for j in range(len(p.all_seeds)):
            current_seed = p.all_seeds[j]
            if kind == 'ad' and self.current_seed is not None:
                current_seed = self.current_seed
            anchor = self.anchor_seed if self.anchor_seed is not None else current_seed
            batch_offset = current_seed - anchor
            if kind == 'ad':
                batch_offset = max(0, min(batch_offset, self.total_batch_size - 1))
            changed = False
            for _, prompt_list, color in prompt_map:
                if not prompt_list:
                    continue
                new_prompt = self.process_single_prompt(prompt_list[j], current_seed, batch_offset, config, color)
                if new_prompt != prompt_list[j]:
                    changed = True
                prompt_list[j] = new_prompt
            if changed:
                print(f"{BColors.YELLOW}[*] Wildcards resolved for seed: {current_seed}{BColors.RESET}")
        if kind == 'batch':
            attrs = {"pos": "all_prompts", "neg": "all_negative_prompts",
                     "hr_pos": "all_hr_prompts", "hr_neg": "all_hr_negative_prompts"}
            for key, raw_map in self.raw_by_image.items():
                target = getattr(self.batch_p, attrs[key], None)
                if not target:
                    continue
                for i, raw in raw_map.items():
                    if not self._has_active_wildcard(raw, config['outer_sep'], config['inner_sep'], config['iter_sym']):
                        continue
                    target[i] = self._with_raw_section(target[i], key, raw)
        if kind == 'ad' and raw_ad:
            self._ad_meta(p, raw_ad, config)

#####################################################################

    def _classify(self, p):
        if getattr(p, '_ad_inner', None):
            return 'ad'
        if p is self.batch_p or getattr(p, '_wc_done', False):
            return 'continuation'
        return 'batch'

    def _ad_meta(self, p, raw_ad, config):
        raw_pos, raw_neg = raw_ad
        key = (raw_pos or "")[:512]
        if key not in self.ad_tab_map:
            self.ad_tab_map[key] = len(self.ad_tab_map)
        idx = self.ad_tab_map[key]
        sfx = "" if idx == 0 else f" {idx + 1}{self._ordinal(idx + 1)}"
        pos = "\n".join(p.all_prompts) if p.all_prompts else None
        neg = "\n".join(p.all_negative_prompts) if p.all_negative_prompts else None
        entries = []
        for adkey, resolved, raw, label in (
            (f"ADetailer prompt{sfx}",          pos, raw_pos, f"ad pos{sfx}"),
            (f"ADetailer negative prompt{sfx}", neg, raw_neg, f"ad neg{sfx}"),
        ):
            if resolved:
                if raw and self._has_active_wildcard(raw, config['outer_sep'], config['inner_sep'], config['iter_sym']):
                    value = self._with_raw_section(resolved, label, raw)
                else:
                    value = resolved
                entries.append((adkey, value))
        self.ad_meta_entries.extend(entries)

        targets = [p] + ([self.batch_p] if self.batch_p is not None and self.batch_p is not p else [])
        for tgt in targets:
            egp = tgt.extra_generation_params
            for adkey, resolved in entries:
                egp[adkey] = resolved

    def identify_wildcard_type(self, token, inner_sep, iter_sym):
        parts = token.split(inner_sep)
        if parts[-1].isdigit():
            line_num = int(parts[-1])
            base_file = parts[-2]
            mode = "I" if parts[0] == iter_sym else "L"
            return mode, base_file, line_num
        elif parts[0] == iter_sym:
            return "I", parts[1] if len(parts) > 1 else parts[0], 1
        elif parts[0].isdigit():
            return "T", parts[1] if len(parts) > 1 else parts[0], int(parts[0])
        return "N", token, 0

    def resolve_wildcard(self, base_file, mode, value, current_seed, color):
        lines = self.get_lines(base_file)
        if lines is None:
            return base_file
        if not lines:
            return ""
        count = len(lines)
        if mode == "L" or mode == "I":
            idx = (int(value) - 1) % count
        elif mode == "T":
            rng = random.Random(current_seed + (int(value) * 100))
            idx = rng.randint(0, count - 1)
        else:
            rng = random.Random(current_seed)
            idx = rng.randint(0, count - 1)
        left_side = f"{base_file}.txt Line {idx+1}"
        print(f"{color}[{mode}] {BColors.YELLOW}{left_side.ljust(35)} ► {lines[idx][:50]}{BColors.RESET}")
        return lines[idx]

    def process_single_prompt(self, prompt, current_seed, batch_offset, config, color, depth=0):
        if depth > 10 or config['outer_sep'] not in prompt:
            return prompt
        out = []
        for text, is_comment in self._split_comments(prompt):
            out.append(text if is_comment
                       else self._resolve_plain(text, current_seed, batch_offset, config, color))
        final_prompt = "".join(out)
        if config['outer_sep'] in final_prompt:
            return self.process_single_prompt(final_prompt, current_seed, batch_offset, config, color, depth + 1)
        return final_prompt

    def _resolve_plain(self, text, current_seed, batch_offset, config, color):
        if config['outer_sep'] not in text:
            return text
        parts = text.split(config['outer_sep'])
        for i in range(1, len(parts), 2):
            token = parts[i]
            mode, base_file, val = self.identify_wildcard_type(token, config['inner_sep'], config['iter_sym'])
            if config['lock_enabled']:
                is_target = (config['lock_method'] == "Lock" and str(val) in config['lock_tiers']) or \
                            (config['lock_method'] == "Unlock" and str(val) not in config['lock_tiers'])
                if mode == "T" and is_target:
                    current_seed = config['lock_seed']
            res_val = (batch_offset + val) if mode == "I" else val
            parts[i] = self.resolve_wildcard(base_file, mode, res_val, current_seed, color)
        return "".join(parts)

    @staticmethod
    def _split_comments(prompt):
        spans = []
        i, n = 0, len(prompt)
        while i < n:
            if prompt.startswith('/*', i):
                end = prompt.find('*/', i + 2)
                end = n if end == -1 else end + 2
                spans.append((i, end))
                i = end
            elif prompt.startswith('//', i) or prompt[i] == '#':
                end = prompt.find('\n', i)
                end = n if end == -1 else end
                spans.append((i, end))
                i = end
            else:
                i += 1
        chunks = []
        pos = 0
        for start, end in spans:
            if start > pos:
                chunks.append((prompt[pos:start], False))
            chunks.append((prompt[start:end], True))
            pos = end
        if pos < len(prompt):
            chunks.append((prompt[pos:], False))
        return chunks or [(prompt, False)]

    def get_lines(self, base_file):
        path = os.path.join(WC_DIR, f"{base_file}.txt")
        entry = self.cache.get(base_file)
        sig = self._stat_sig(path)
        if sig is None:
            if entry is not None:
                print(f"{BColors.YELLOW}[!] {base_file}.txt vanished, serving cached copy "
                      f"({len(entry[1])} lines){BColors.RESET}")
                return entry[1]
            print(f"{BColors.RED}[*] Wildcard missing: {base_file}.txt{BColors.RESET}")
            return None
        if sig[1] == 0 and entry is not None:
            print(f"{BColors.YELLOW}[!] {base_file}.txt mid-write (0 bytes), serving cached copy "
                  f"({len(entry[1])} lines){BColors.RESET}")
            return entry[1]
        if entry is not None and entry[0] == sig:
            return entry[1]
        with open(path, encoding="utf8") as f:
            content = f.read()
        lines = content.splitlines()
        if entry is not None:
            print(f"{BColors.CYAN}[~] {base_file}.txt changed mid-run, cache refreshed "
                  f"({len(entry[1])} -> {len(lines)} lines){BColors.RESET}")
        self.cache[base_file] = (sig, lines)
        return lines

    def _has_active_wildcard(self, text, outer_sep, inner_sep, iter_sym):
        if not text or outer_sep not in text:
            return False
        for chunk, is_comment in self._split_comments(text):
            if is_comment:
                continue
            parts = chunk.split(outer_sep)
            for i in range(1, len(parts), 2):
                mode, base_file, val = self.identify_wildcard_type(parts[i], inner_sep, iter_sym)
                if mode != "N":
                    return True
                if os.path.exists(os.path.join(WC_DIR, f"{base_file}.txt")):
                    return True
        return False

#####################################################################

    @staticmethod
    def _with_raw_section(text, key, raw):
        MARK = "/* --- Raw Wildcard Prompt ---"
        pos = text.find(MARK)
        if pos != -1:
            text = text[:pos].rstrip()
        pos = raw.find(MARK)
        if pos != -1:
            raw = raw[:pos].rstrip()
        raw = raw.replace("*/", "* /")
        section = f"{MARK} ({key})\n\n{raw}\n*/"
        return f"{text}\n\n{section}"

    @staticmethod
    def _stat_sig(path):
        try:
            st = os.stat(path)
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size, st.st_ino, st.st_ctime_ns)

    @staticmethod
    def _ordinal(n):
        if n % 100 in (11, 12, 13):
            return "th"
        return {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")

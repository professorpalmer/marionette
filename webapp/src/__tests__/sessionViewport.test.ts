import { createElement } from "react";
import { cleanup, render } from "@testing-library/react";
import { afterEach } from "vitest";
import { TranscriptList } from "../components/TranscriptList";
import type { TranscriptViewportHandle } from "../components/conversation/sessionViewport";
import { expect, it } from "vitest";

afterEach(cleanup);
it("mounted transcript exposes anchor capture and restores against changed row geometry", () => {
 const container = document.createElement("div");
 document.body.appendChild(container);
 const viewportRef: {current: TranscriptViewportHandle | null} = {current:null};
 const scrollContainerRef = {current:container};
 render(createElement(TranscriptList, {
  items:[{kind:"msg",msg:{role:"user",text:"interior"}}],
  status:"idle",compactingStatus:null,editingIndex:null,auto:false,plan:false,
  scrollContainerRef,viewportRef,onEditMessage:()=>{},onExecuteSend:()=>{},
  onImageClick:()=>{},onSetCard:()=>{},onExecutePlan:()=>{},onCommandApproval:()=>{},
 }), {container});
 const row = container.querySelector<HTMLElement>("[data-viewport-key]");
 if (!row || !viewportRef.current) throw new Error("Viewport handle or row missing");
 Object.defineProperty(container,"scrollHeight",{value:2000,configurable:true});
 Object.defineProperty(container,"clientHeight",{value:600,configurable:true});
 container.scrollTop = 100;
 let layoutReads = 0;
 row.getBoundingClientRect = () => { layoutReads += 1; return new DOMRect(0,-20,500,300); };
 // Pinned to the tail (every streamed token while following): no layout reads.
 expect(viewportRef.current.capture(true)).toEqual({kind:"tail"});
 expect(layoutReads).toBe(0);
 const saved = viewportRef.current.capture(false);
 expect(layoutReads).toBe(1);
 expect(saved.kind).toBe("anchor");
 row.getBoundingClientRect = () => new DOMRect(0,380,500,300);
 viewportRef.current.restore(saved);
 expect(container.scrollTop).toBe(500);
 viewportRef.current.restore({kind:"tail"});
 expect(container.scrollTop).toBe(1400);
});

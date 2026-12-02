import React, { useState, useMemo, useRef } from 'react';
import { useWorkflow } from '../../context/WorkflowContext';
import { DownloadPdfButton } from '../common/DownloadPdfButton';
import { getTimetablePdfFilename } from '../../utils/timetablePdfExport';
import smvitmLogo from '../../assets/smvitm_logo.webp';
import sodeLogo from '../../assets/sode_group_logo.png';

const ACADEMIC_YEARS = ['2026–2027', '2025–2026', '2027–2028'];
const STUDENT_YEARS = ['First Year'];
const SEMESTERS = ['Odd Semester', 'Even Semester'];
const DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'] as const;

export const BasicScienceFinalTimetables: React.FC = () => {
  const {
    physicsSubjects,
    chemistrySubjects,
    physicsSections,
    chemistrySections,
    cycleTimetables,
  } = useWorkflow();

  // Selectors
  const [selectedAcademicYear, setSelectedAcademicYear] = useState('2026–2027');
  const [selectedStudentYear] = useState('First Year');
  const [selectedSemester, setSelectedSemester] = useState('Odd Semester');
  const [selectedCycle, setSelectedCycle] = useState<'Chemistry' | 'Physics'>('Physics');

  const activeSections = selectedCycle === 'Chemistry' ? chemistrySections : physicsSections;
  const [selectedSection, setSelectedSection] = useState(activeSections[0] || 'Section A');

  // Sync section if cycle changes
  React.useEffect(() => {
    if (!activeSections.includes(selectedSection) && activeSections.length > 0) {
      setSelectedSection(activeSections[0]);
    }
  }, [selectedCycle, activeSections, selectedSection]);

  const timetableKey = `${selectedCycle}_${selectedAcademicYear}_${selectedSemester}_${selectedSection}`;
  const currentTimetable = cycleTimetables[timetableKey];
  const placements = currentTimetable?.placements || [];
  const isFinalized = currentTimetable?.isLocked || false;

  const subjects = selectedCycle === 'Chemistry' ? chemistrySubjects : physicsSubjects;

  // Table 1 Course Mapping calculation identical to DeptTimetableViewer
  const courseSummary = useMemo(() => {
    const map = new Map<
      string,
      { code: string; title: string; facultyName: string; type: string; hours: number }
    >();

    placements.forEach((p) => {
      const code = (p.subjectCode || '').trim();
      if (!code) return;
      const codeKey = code.toUpperCase();
      const existing = map.get(codeKey);

      const orig = subjects.find(
        (s) => (s.code || '').trim().toUpperCase() === codeKey
      );
      const type = orig?.type || (p.isDeanLocked ? 'Institutional Slot' : 'Theory');

      if (!existing) {
        map.set(codeKey, {
          code,
          title: p.subjectName || orig?.name || code,
          facultyName: p.facultyName || 'Staff',
          type,
          hours: p.duration || 1,
        });
      } else {
        existing.hours += (p.duration || 1);
      }
    });

    return Array.from(map.values());
  }, [placements, subjects]);

  const timetableDocRef = useRef<HTMLDivElement>(null);

  const assignedRoom = useMemo(() => {
    return placements.find(
      (p) =>
        p.room &&
        p.room.trim() &&
        p.room !== 'AB-101' &&
        p.room !== 'AB-103' &&
        p.room !== 'LH-201' &&
        !p.room.toLowerCase().includes('provisional')
    )?.room;
  }, [placements]);

  return (
    <div className="space-y-4 animate-fade-in text-ink">
      {/* Top Banner & Selectors Card (Hidden on Print) */}
      <div className="p-3.5 sm:p-4 bg-surface rounded-card border border-border-beige shadow-crisp space-y-3 print:hidden">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-2.5 border-b border-border-beige">
          <div>
            <div className="flex items-center gap-2 mb-0.5">
              <span className="text-[10px] font-mono uppercase tracking-wider text-ink-light">
                First-Year Class &amp; Cycle Schedules
              </span>
              <span className="px-2 py-0.5 rounded text-[10px] font-mono font-semibold uppercase tracking-wider bg-emerald-100 text-emerald-800 border border-emerald-300">
                Official Basic Science Timetables
              </span>
            </div>
            <h2 className="font-headline text-xl sm:text-2xl font-semibold text-primary">
              Timetable Viewer
            </h2>
            <p className="text-xs text-ink-muted mt-0.5 leading-relaxed">
              Examine finalized first-year foundational class schedules following the VTU academic blueprint.
            </p>
          </div>

          <DownloadPdfButton
            targetRef={timetableDocRef}
            filename={() =>
              getTimetablePdfFilename({
                cycle: selectedCycle,
                studentYear: 'First Year',
                semester: selectedSemester,
                section: selectedSection,
              })
            }
            label="Download PDF"
          />
        </div>

        {/* 5 Dynamic Selectors Row matching DeptTimetableViewer */}
        <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 lg:grid-cols-5 gap-2.5 pt-0.5">
          <div>
            <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
              Academic Year
            </label>
            <select
              value={selectedAcademicYear}
              onChange={(e) => setSelectedAcademicYear(e.target.value)}
              className="w-full px-2.5 py-1 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
            >
              {ACADEMIC_YEARS.map((y) => (
                <option key={y} value={y}>
                  {y}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
              Student Year
            </label>
            <select
              value={selectedStudentYear}
              disabled
              className="w-full px-2.5 py-1 text-xs bg-canvas-muted rounded border border-border-beige text-ink-muted font-semibold cursor-not-allowed"
            >
              {STUDENT_YEARS.map((y) => (
                <option key={y} value={y}>
                  {y}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
              Semester
            </label>
            <select
              value={selectedSemester}
              onChange={(e) => setSelectedSemester(e.target.value)}
              className="w-full px-2.5 py-1 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
            >
              {SEMESTERS.map((sem) => (
                <option key={sem} value={sem}>
                  {sem}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
              Instructional Cycle
            </label>
            <select
              value={selectedCycle}
              onChange={(e) => {
                const nextCycle = e.target.value as 'Chemistry' | 'Physics';
                setSelectedCycle(nextCycle);
                const nextSecs = nextCycle === 'Chemistry' ? chemistrySections : physicsSections;
                setSelectedSection(nextSecs[0] || 'Section A');
              }}
              className="w-full px-2.5 py-1 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
            >
              <option value="Physics">Physics Cycle</option>
              <option value="Chemistry">Chemistry Cycle</option>
            </select>
          </div>

          <div>
            <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
              Section
            </label>
            <select
              value={selectedSection}
              onChange={(e) => setSelectedSection(e.target.value)}
              className="w-full px-2.5 py-1 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
            >
              {activeSections.map((sec) => (
                <option key={sec} value={sec}>
                  {sec}
                </option>
              ))}
            </select>
          </div>
        </div>
      </div>

      {/* Official Timetable Document Container (Identical to DeptTimetableViewer) */}
      <div
        ref={timetableDocRef}
        className="bg-white p-4 sm:p-6 rounded-card border border-border-beige shadow-crisp space-y-4 print:p-0 print:border-none print:shadow-none"
      >
        {/* Institutional Header matching DeptTimetableViewer exactly */}
        <div className="pb-3 border-b-2 border-primary space-y-1">
          <div className="flex items-center justify-between gap-4">
            <img
              src={smvitmLogo}
              alt="SMVITM Logo"
              className="h-14 sm:h-16 w-auto object-contain flex-shrink-0"
            />
            <div className="text-center flex-1 min-w-0">
              <div className="text-[10px] font-mono uppercase tracking-widest text-ink-light font-semibold">
                SHRI SODE VADIRAJA MUTT EDUCATION TRUST (R)
              </div>
              <h2 className="font-headline font-bold text-base sm:text-lg text-[#530e21] tracking-wide uppercase leading-tight">
                Shri Madhwa Vadiraja Institute of Technology &amp; Management
              </h2>
              <p className="text-[10px] text-ink-muted">
                Vishwothama Nagar, Bantakal, Udupi – 574 115, Karnataka
              </p>
              <div className="pt-0.5">
                <p className="text-xs sm:text-sm font-bold text-primary uppercase">
                  Department of Basic Science &amp; Foundational Engineering
                </p>
                <div className="inline-block mt-0.5 px-2.5 py-0.5 bg-canvas-muted rounded text-[10px] sm:text-[11px] font-mono font-semibold text-primary border border-border-subtle">
                  CLASS TIMETABLE — ACADEMIC YEAR {selectedAcademicYear} ({selectedCycle.toUpperCase()} CYCLE — {selectedSemester.toUpperCase()})
                </div>
              </div>
            </div>
            <img
              src={sodeLogo}
              alt="Sode Group Logo"
              className="h-12 sm:h-14 w-auto object-contain flex-shrink-0"
            />
          </div>

          <div className="flex flex-wrap items-center justify-center gap-3 text-xs font-mono text-ink-muted pt-1 border-t border-border-subtle/50">
            <span>Class: <strong>First Year</strong></span>
            <span>•</span>
            <span>Cycle: <strong>{selectedCycle}</strong></span>
            <span>•</span>
            <span>Section: <strong>{selectedSection}</strong></span>
            {assignedRoom ? (
              <>
                <span>•</span>
                <span>Room: <strong>{assignedRoom}</strong></span>
              </>
            ) : null}
            <span>•</span>
            <span className="text-emerald-700 font-semibold">Official Timetable</span>
          </div>
        </div>

        {/* Status notice */}
        {!isFinalized && (
          <div className="p-2 bg-amber-50 border border-amber-300 rounded text-xs text-amber-900 font-medium text-center print:hidden">
            ⚠️ Notice: This timetable is currently in <strong>DRAFT</strong> mode and has not yet been locked for public dissemination.
          </div>
        )}

        {/* Table 0: VTU Weekly Schedule Grid matching DeptTimetableViewer */}
        <div className="overflow-x-auto">
          <table className="w-full border-collapse border border-black text-xs select-none">
            <thead>
              <tr className="bg-[#993366] text-white font-mono text-[11px] border border-black">
                <th className="py-2 px-1.5 text-center font-bold border border-black bg-[#993366] text-white w-[84px] min-w-[80px] uppercase text-[10px]">
                  DAY/TIME
                </th>
                <th className="py-2 px-1 text-center font-semibold border border-black bg-[#993366] text-white min-w-[88px]">
                  <div className="font-bold text-[10px]">I</div>
                  <div className="text-[8px] opacity-90 font-mono">9:00–9:55</div>
                </th>
                <th className="py-2 px-1 text-center font-semibold border border-black bg-[#993366] text-white min-w-[88px]">
                  <div className="font-bold text-[10px]">II</div>
                  <div className="text-[8px] opacity-90 font-mono">9:55–10:50</div>
                </th>
                <th className="py-2 px-0.5 text-center font-bold border border-black bg-[#EFCDDE] text-black w-[42px] min-w-[40px] text-[9px] uppercase tracking-wider">
                  <div className="[writing-mode:vertical-rl] rotate-180 text-[8px] font-bold text-center mx-auto tracking-widest uppercase text-black">
                    TEA BREAK
                  </div>
                </th>
                <th className="py-2 px-1 text-center font-semibold border border-black bg-[#993366] text-white min-w-[88px]">
                  <div className="font-bold text-[10px]">III</div>
                  <div className="text-[8px] opacity-90 font-mono">11:10–12:05</div>
                </th>
                <th className="py-2 px-1 text-center font-semibold border border-black bg-[#993366] text-white min-w-[88px]">
                  <div className="font-bold text-[10px]">IV</div>
                  <div className="text-[8px] opacity-90 font-mono">12:05–1:00</div>
                </th>
                <th className="py-2 px-0.5 text-center font-bold border border-black bg-[#EFCDDE] text-black w-[42px] min-w-[40px] text-[9px] uppercase tracking-wider">
                  <div className="[writing-mode:vertical-rl] rotate-180 text-[8px] font-bold text-center mx-auto tracking-widest uppercase text-black">
                    LUNCH
                  </div>
                </th>
                <th className="py-2 px-1 text-center font-semibold border border-black bg-[#993366] text-white min-w-[88px]">
                  <div className="font-bold text-[10px]">V</div>
                  <div className="text-[8px] opacity-90 font-mono">1:55–2:50</div>
                </th>
                <th className="py-2 px-0.5 text-center font-bold border border-black bg-[#EFCDDE] text-black w-[42px] min-w-[40px] text-[9px] uppercase tracking-wider">
                  <div className="[writing-mode:vertical-rl] rotate-180 text-[8px] font-bold text-center mx-auto tracking-widest uppercase text-black">
                    LEISURE
                  </div>
                </th>
                <th className="py-2 px-1 text-center font-semibold border border-black bg-[#993366] text-white min-w-[88px]">
                  <div className="font-bold text-[10px]">VI</div>
                  <div className="text-[8px] opacity-90 font-mono">3:00–3:55</div>
                </th>
                <th className="py-2 px-1 text-center font-semibold border border-black bg-[#993366] text-white min-w-[88px]">
                  <div className="font-bold text-[10px]">VII</div>
                  <div className="text-[8px] opacity-90 font-mono">3:55–4:45</div>
                </th>
              </tr>
            </thead>
            <tbody>
              {DAYS.map((day) => {
                return (
                  <tr key={day} className="border border-black h-[52px]">
                    {/* Day Column */}
                    <td className="py-1 px-1.5 text-center font-bold font-mono text-[10px] uppercase border border-black bg-canvas-paper text-ink">
                      {day.substring(0, 3)}
                    </td>

                    {/* Period 1 */}
                    {renderGridCell(day, 1)}

                    {/* Period 2 */}
                    {renderGridCell(day, 2)}

                    {/* Tea Break */}
                    <td className="p-0 border border-black bg-[#EFCDDE] text-center" />

                    {/* Period 3 */}
                    {renderGridCell(day, 3)}

                    {/* Period 4 */}
                    {renderGridCell(day, 4)}

                    {/* Lunch Break */}
                    <td className="p-0 border border-black bg-[#EFCDDE] text-center" />

                    {/* Period 5 */}
                    {renderGridCell(day, 5)}

                    {/* Leisure Break */}
                    <td className="p-0 border border-black bg-[#EFCDDE] text-center" />

                    {/* Period 6 */}
                    {renderGridCell(day, 6)}

                    {/* Period 7 */}
                    {renderGridCell(day, 7)}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>

        {/* Table 1: Course and Faculty Mapping Table matching DeptTimetableViewer */}
        <div className="pt-2">
          <h4 className="font-headline font-bold text-xs uppercase tracking-wider text-primary mb-1">
            Table 1: Course &amp; Faculty Mapping
          </h4>
          <table className="w-full border-collapse border border-black text-xs text-left">
            <thead>
              <tr className="bg-[#993366] text-white font-mono text-[10px] border border-black">
                <th className="py-1.5 px-2 border border-black w-10 text-center">SL</th>
                <th className="py-1.5 px-2 border border-black w-24">COURSE CODE</th>
                <th className="py-1.5 px-2 border border-black">COURSE TITLE</th>
                <th className="py-1.5 px-2 border border-black">FACULTY IN-CHARGE</th>
                <th className="py-1.5 px-2 border border-black w-28">TYPE</th>
                <th className="py-1.5 px-2 border border-black w-16 text-center">HRS/WK</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-black font-mono text-[11px]">
              {courseSummary.length === 0 ? (
                <tr>
                  <td colSpan={6} className="py-3 text-center text-ink-muted italic border border-black">
                    No eligible subjects added to this class timetable yet.
                  </td>
                </tr>
              ) : (
                courseSummary.map((item, idx) => (
                  <tr key={item.code} className="border border-black">
                    <td className="py-1 px-2 border border-black text-center">{idx + 1}</td>
                    <td className="py-1 px-2 border border-black font-bold text-primary">{item.code}</td>
                    <td className="py-1 px-2 border border-black font-sans font-medium text-ink">{item.title}</td>
                    <td className="py-1 px-2 border border-black font-sans">{item.facultyName}</td>
                    <td className="py-1 px-2 border border-black text-ink-muted">{item.type}</td>
                    <td className="py-1 px-2 border border-black text-center font-bold">{item.hours}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>

        {/* Signatures Footer matching DeptTimetableViewer */}
        <div className="grid grid-cols-3 gap-4 pt-8 text-center text-xs font-semibold text-ink border-t border-border-subtle mt-4">
          <div>
            <span className="block font-bold">Prof. Rajesh Shetty</span>
            <span className="text-[10px] text-ink-muted">Timetable Coordinator</span>
          </div>
          <div>
            <span className="block font-bold">Dr. Ravindra Shenoy</span>
            <span className="text-[10px] text-ink-muted">Basic Science Coordinator</span>
          </div>
          <div>
            <span className="block font-bold">Dr. Thirumaleshwara Bhat</span>
            <span className="text-[10px] text-ink-muted">Principal, SMVITM</span>
          </div>
        </div>
      </div>
    </div>
  );

  // Helper to render grid cell identical to DeptTimetableViewer
  function renderGridCell(day: (typeof DAYS)[number], period: number) {
    const placement = placements.find(
      (p) => p.day === day && period >= p.startPeriod && period < p.startPeriod + p.duration
    );

    if (placement && placement.startPeriod !== period) {
      return null;
    }

    const colSpan = placement ? placement.duration : 1;

    if (placement) {
      return (
        <td
          key={`${day}-${period}`}
          colSpan={colSpan}
          className={`p-1 border border-black text-center align-middle ${
            placement.isDeanLocked ? 'bg-amber-50/70' : 'bg-white'
          }`}
        >
          <div className="flex flex-col items-center justify-center p-0.5 min-h-[44px]">
            <span className="font-mono font-bold text-primary text-[10px] leading-tight block">
              {placement.subjectCode}
            </span>
            <span className="text-[9px] text-ink font-semibold truncate max-w-[120px] block leading-tight">
              {placement.subjectName}
            </span>
            <span className="text-[8px] text-ink-muted font-mono truncate max-w-[120px] block leading-tight">
              {placement.facultyName} {placement.room ? `• ${placement.room}` : ''}
            </span>
          </div>
        </td>
      );
    }

    return (
      <td key={`${day}-${period}`} className="p-1 border border-black text-center align-middle bg-white">
        <span className="text-[10px] text-ink-light/50">—</span>
      </td>
    );
  }
};
